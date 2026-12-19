"""A loopback-only adapter for an existing Qwen3-Embedding-4B endpoint.

One instance belongs to one trusted scope. No model process, embedding corpus,
file cache, proxy, redirect, download, API key or automatic retry is used.
"""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import http.client
import json
import math
import threading
import time

import numpy as np

MODEL="Qwen3-Embedding-4B"
DIMENSIONS=1024
ENCODER_SHA256="2b0cf8f17b4c723c27303015383c27ec4bf2d8314bb677d05e920dd70bb0f16b"
HOST="127.0.0.1"
DEFAULT_PORT=18883
BYTE_BUDGET=4050
MAX_TEXT_BYTES=4*1024*1024

class EmbeddingUnavailable(RuntimeError):
    """The local model could not return a verified complete batch."""

def require(ok,reason):
    if not ok:
        raise EmbeddingUnavailable(reason)

def _scope(name):
    if type(name) is not str or not name.strip():
        raise ValueError("A nonempty authorization scope is required")
    return hashlib.sha256(name.encode("utf8")).digest()

def _remaining(end):
    seconds=end-time.monotonic()
    if seconds<=0:
        raise EmbeddingUnavailable("Local embedding deadline exceeded")
    return seconds

class LocalEmbeddings:
    """Synchronous callable, bounded memory cache, one active domain per instance."""
    def __init__(self,scope,*,timeout=8.0,max_cache=4096,port=DEFAULT_PORT,batch_size=24,
                 native_port=None):
        if type(port) is not int or not 1<=port<=65535:
            raise ValueError("Expected a loopback TCP port")
        if type(max_cache) is not int or not 0<=max_cache<=65536:
            raise ValueError("Invalid cache entry limit")
        if type(batch_size) is not int or not 1<=batch_size<=64:
            raise ValueError("Invalid batch size")
        if type(timeout) not in (float,int) or not math.isfinite(timeout) or timeout<=0:
            raise ValueError("Invalid timeout")
        self._scope=_scope(scope)
        self._timeout=float(timeout)
        self._max_cache=max_cache
        self._port=port
        if native_port is not None and (type(native_port) is not int or not 1<=native_port<=65535):
            raise ValueError("Invalid loopback tokenizer port")
        self._native_port=native_port or (18975 if port==DEFAULT_PORT else None)
        self._native_verified=False
        self._batch_size=batch_size
        self._cache=OrderedDict()
        self._lock=threading.RLock()
        self._closed=False
        self._verified=False
        self._stats=dict(calls=0,input_rows=0,hits=0,misses=0,requests=0,probes=0,tokenizations=0,split_rows=0,
                         fragments=0,errors=0,evictions=0,invalidations=0,external_calls=0)

    @property
    def stats(self):
        with self._lock:
            return dict(self._stats,entries=len(self._cache),cache_bytes=len(self._cache)*DIMENSIONS*4)

    def clear(self):
        with self._lock:
            self._cache.clear()
            self._verified=False
            self._native_verified=False
            self._stats["invalidations"]+=1

    def bind_scope(self,scope):
        """Switch to another granted domain only after dropping the old domain's cached vectors."""
        identity=_scope(scope)
        with self._lock:
            if self._closed:
                raise EmbeddingUnavailable("Embedding adapter closed")
            if identity!=self._scope:
                self.clear()
                self._scope=identity
        return self

    def close(self):
        with self._lock:
            self.clear()
            self._closed=True

    def __enter__(self):
        if self._closed:
            raise EmbeddingUnavailable("Embedding adapter closed")
        return self

    def __exit__(self,*exc):
        self.close()

    def _request(self,end,payload=None,*,native=False,tokenize=False):
        port=self._native_port if native else self._port
        require(port is not None,"A local native tokenizer is required for long inputs")
        connection=http.client.HTTPConnection(HOST,port,timeout=_remaining(end))
        try:
            if payload is None:
                self._stats["probes"]+=1
                connection.request("GET","/v1/models",headers={"Connection":"close"})
            else:
                self._stats["tokenizations" if tokenize else "requests"]+=1
                body=json.dumps(payload,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode("utf8")
                connection.request("POST","/tokenize" if tokenize else "/v1/embeddings",body,headers={
                    "Content-Type":"application/json","Connection":"close"})
            if connection.sock is not None:
                connection.sock.settimeout(_remaining(end))
            response=connection.getresponse()
            require(response.status==200,"Local embedding response failed")
            limit=(32 if tokenize else 8)*1024*1024
            raw=response.read(limit+1)
            require(0<len(raw)<=limit,"Local response too large")
            _remaining(end)
            obj=json.loads(raw)
            require(type(obj) is dict,"Invalid local response")
            return obj
        except (OSError,ValueError,http.client.HTTPException,OverflowError) as exc:
            raise EmbeddingUnavailable("Local embedding endpoint unavailable or invalid") from None
        finally:
            connection.close()

    def _identify(self,end,*,native=False):
        if not (self._native_verified if native else self._verified):
            identity=self._request(end,native=native)
            rows=identity.get("data")
            require(type(rows) is list and len(rows)==1 and type(rows[0]) is dict and rows[0].get("id")==MODEL,
                    "Unexpected model at local embedding endpoint")
            if native:
                self._native_verified=True
            else:
                self._verified=True

    def _batch(self,texts,end,*,native=False):
        self._identify(end,native=native)
        payload=dict(model=MODEL,input=texts,encoding_format="float")
        if not native:
            payload["dimensions"]=DIMENSIONS
        result=self._request(end,payload,native=native)
        require(result.get("model")==MODEL,"Unexpected local model name")
        rows=result.get("data")
        require(type(rows) is list and len(rows)==len(texts),"Incomplete local embedding batch")
        received=set()
        vectors=np.empty((len(rows),DIMENSIONS),dtype="<f4")
        for row in rows:
            require(type(row) is dict and type(row.get("index")) is int,"Missing embedding order")
            position=row["index"]
            require(0<=position<len(texts) and position not in received,"Invalid embedding order")
            received.add(position)
            sequence=row.get("embedding")
            require(type(sequence) is list and len(sequence)==(2560 if native else DIMENSIONS) and
                    all(type(x) in (int,float) and math.isfinite(x) for x in sequence),"Invalid embedding shape or value")
            vectors[position]=sequence[:DIMENSIONS]
        norm=np.linalg.norm(vectors.astype(float),axis=1,keepdims=True)
        require(bool(np.isfinite(norm).all() and np.min(norm)>0 and
                     (native or np.max(np.abs(norm-1))<.005)),"Invalid local embedding norm")
        _remaining(end)
        return np.asarray(vectors/norm,dtype="<f4")

    def _long(self,text,end):
        # Follow the original Qwen token boundary and EOS pooling. Never use
        # byte or character estimates to eliminate part of a user's message.
        self._identify(end)
        self._identify(end,native=True)
        packet=self._request(end,dict(content=text,add_special=True,parse_special=True),native=True,tokenize=True)
        tokens=packet.get("tokens")
        require(type(tokens) is list and len(tokens)>1 and tokens[-1]==151643 and
                all(type(t) is int and 0<=t<160000 for t in tokens),"Invalid local tokenization")
        if len(tokens)<=4096:
            self._stats["fragments"]+=1
            return self._batch([text],end)[0]
        self._stats["split_rows"]+=1
        data=tokens[:-1]
        result=np.zeros(DIMENSIONS,dtype=np.float64)
        for offset in range(0,len(data),4095):
            current=data[offset:offset+4095]
            value=self._batch([current+[151643]],end,native=True)[0]
            result+=value.astype(float)*len(current)
            self._stats["fragments"]+=1
        return result

    def _compute(self,texts,end):
        result=np.zeros((len(texts),DIMENSIONS),dtype=np.float64)
        pending=[]
        capacity=0
        def emit(items):
            vectors=self._batch([text for _,text,_ in items],end)
            for (index,text,size),value in zip(items,vectors,strict=True):
                result[index]+=value.astype(float)*size
        for index,text in enumerate(texts):
            size=len(text.encode("utf8"))
            if pending and (capacity+size+4>BYTE_BUDGET+4 or len(pending)>=self._batch_size):
                emit(pending)
                capacity=0
                pending=[]
            if size>BYTE_BUDGET:
                result[index]=self._long(text,end)
                continue
            self._stats["fragments"]+=1
            pending.append((index,text,1))
            capacity+=size+4
        if pending:
            emit(pending)
        norm=np.linalg.norm(result,axis=1,keepdims=True)
        require(bool(np.isfinite(norm).all() and np.min(norm)>0),"Invalid merged embedding")
        return np.asarray(result/norm,dtype="<f4")

    def encode(self,texts):
        if type(texts) is not list or any(type(text) is not str or not text.strip() for text in texts):
            raise ValueError("Expected a list of nonblank user strings")
        if any(len(t.encode("utf8"))>MAX_TEXT_BYTES for t in texts):
            raise EmbeddingUnavailable("Input exceeds the safe request size")
        deadline=time.monotonic()+self._timeout
        if not self._lock.acquire(timeout=self._timeout):
            raise EmbeddingUnavailable("Local encoder busy")
        try:
            if self._closed:
                raise EmbeddingUnavailable("Embedding adapter closed")
            self._stats["calls"]+=1
            self._stats["input_rows"]+=len(texts)
            if not texts:
                return np.empty((0,DIMENSIONS),dtype="<f4")
            ids=[hashlib.sha256(self._scope+t.encode("utf8")).digest() for t in texts]
            missing={}
            available={}
            for key,text in zip(ids,texts,strict=True):
                if key in self._cache:
                    available[key]=self._cache[key]
                    self._cache.move_to_end(key)
                else:
                    missing[key]=text
            self._stats["misses"]+=len(missing)
            self._stats["hits"]+=len(texts)-len(missing)
            if missing:
                try:
                    values=self._compute(list(missing.values()),deadline)
                    _remaining(deadline)
                except (EmbeddingUnavailable,ValueError,TypeError,OverflowError) as exc:
                    self._stats["errors"]+=1
                    self._verified=False
                    self._native_verified=False
                    if isinstance(exc,EmbeddingUnavailable):
                        raise
                    raise EmbeddingUnavailable("Invalid local model response") from None
                for key,value in zip(missing,values,strict=True):
                    available[key]=value.copy()
                    if self._max_cache:
                        self._cache[key]=available[key]
                        if len(self._cache)>self._max_cache:
                            self._cache.popitem(last=False)
                            self._stats["evictions"]+=1
            return np.stack([available[key] for key in ids])
        finally:
            self._lock.release()

    __call__=encode
