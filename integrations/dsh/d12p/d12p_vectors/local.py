"""A loopback-only adapter for a local OpenAI-compatible embedding endpoint.

One instance belongs to one trusted scope. No model process, embedding corpus,
file cache, proxy, redirect, download, API key or automatic retry is used.
"""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import http.client
import json
import math
import os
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

def _env_int(name):
    raw=os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid integer in {name}") from exc

class LocalEmbeddings:
    """Synchronous callable, bounded memory cache, one active domain per instance."""
    def __init__(self,scope,*,timeout=8.0,max_cache=4096,port=None,batch_size=24,
                 native_port=None,model=None,dimensions=None,max_tokens=4096,eos_token_id=None):
        eff_port=DEFAULT_PORT if port is None else port
        if port is None:
            env_port=_env_int("D12P_EMBEDDING_PORT")
            if env_port is not None:
                eff_port=env_port
        if type(eff_port) is not int or not 1<=eff_port<=65535:
            raise ValueError("Expected a loopback TCP port")
        if type(max_cache) is not int or not 0<=max_cache<=65536:
            raise ValueError("Invalid cache entry limit")
        if type(batch_size) is not int or not 1<=batch_size<=64:
            raise ValueError("Invalid batch size")
        if type(timeout) not in (float,int) or not math.isfinite(timeout) or timeout<=0:
            raise ValueError("Invalid timeout")
        eff_model=model if model is not None else (os.environ.get("D12P_EMBEDDING_MODEL") or "").strip() or None
        if eff_model is not None and (type(eff_model) is not str or not eff_model.strip()):
            raise ValueError("Invalid embedding model name")
        eff_dims=dimensions if dimensions is not None else _env_int("D12P_EMBEDDING_DIMENSIONS")
        if eff_dims is not None and (type(eff_dims) is not int or eff_dims<=0):
            raise ValueError("Invalid embedding dimensions")
        if type(max_tokens) is not int or max_tokens<2:
            raise ValueError("Invalid max_tokens")
        if eos_token_id is not None and (type(eos_token_id) is not int or eos_token_id<0):
            raise ValueError("Invalid eos_token_id")
        self._scope=_scope(scope)
        self._timeout=float(timeout)
        self._max_cache=max_cache
        self._port=eff_port
        eff_native_port=native_port if native_port is not None else _env_int("D12P_NATIVE_PORT")
        if eff_native_port is not None and (type(eff_native_port) is not int or not 1<=eff_native_port<=65535):
            raise ValueError("Invalid loopback tokenizer port")
        self._native_port=eff_native_port or (18975 if eff_port==DEFAULT_PORT else None)
        self._expected_model=eff_model
        self._resolved_model=eff_model
        self._requested_dimensions=eff_dims
        self._resolved_dimensions=eff_dims
        self._max_tokens=max_tokens
        self._eos_token_id=eos_token_id
        self._native_verified=False
        self._batch_size=batch_size
        self._cache=OrderedDict()
        self._lock=threading.RLock()
        self._closed=False
        self._verified=False
        self._stats=dict(calls=0,input_rows=0,hits=0,misses=0,requests=0,probes=0,tokenizations=0,split_rows=0,
                         fragments=0,errors=0,evictions=0,invalidations=0,external_calls=0)

    @property
    def model_name(self):
        with self._lock:
            return self._resolved_model

    @property
    def dimensions(self):
        with self._lock:
            return self._resolved_dimensions

    @property
    def encoder_id(self):
        with self._lock:
            name=self._resolved_model
            dim=self._resolved_dimensions
        if name is None:
            return ENCODER_SHA256
        if name==MODEL and (dim is None or dim==DIMENSIONS):
            return ENCODER_SHA256
        return hashlib.sha256(f"{name}:{dim or 0}".encode("utf8")).hexdigest()

    @property
    def stats(self):
        with self._lock:
            dim=self._resolved_dimensions or DIMENSIONS
            return dict(self._stats,entries=len(self._cache),cache_bytes=len(self._cache)*dim*4)

    def clear(self):
        with self._lock:
            self._cache.clear()
            self._verified=False
            self._native_verified=False
            if self._expected_model is None:
                self._resolved_model=None
            if self._requested_dimensions is None:
                self._resolved_dimensions=None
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
            require(type(rows) is list and len(rows)==1 and type(rows[0]) is dict
                    and type(rows[0].get("id")) is str and bool(rows[0]["id"].strip()),
                    "Unexpected model at local embedding endpoint")
            found=rows[0]["id"]
            if self._expected_model is not None:
                require(found==self._expected_model,"Unexpected model at local embedding endpoint")
            elif self._resolved_model is not None:
                require(found==self._resolved_model,"Mismatched model across local embedding endpoints")
            else:
                self._resolved_model=found
            if native:
                self._native_verified=True
            else:
                self._verified=True

    def _batch(self,texts,end,*,native=False):
        self._identify(end,native=native)
        active_model=self._resolved_model
        payload=dict(model=active_model,input=texts,encoding_format="float")
        if not native and self._requested_dimensions is not None:
            payload["dimensions"]=self._requested_dimensions
        result=self._request(end,payload,native=native)
        require(result.get("model")==active_model,"Unexpected local model name")
        rows=result.get("data")
        require(type(rows) is list and len(rows)==len(texts),"Incomplete local embedding batch")
        received=set()
        raw_vectors=[None]*len(texts)
        target_dim=self._resolved_dimensions
        for row in rows:
            require(type(row) is dict and type(row.get("index")) is int,"Missing embedding order")
            position=row["index"]
            require(0<=position<len(texts) and position not in received,"Invalid embedding order")
            received.add(position)
            sequence=row.get("embedding")
            require(type(sequence) is list and len(sequence)>0 and
                    all(type(x) in (int,float) and math.isfinite(x) for x in sequence),
                    "Invalid embedding shape or value")
            if target_dim is None:
                target_dim=len(sequence)
            if native:
                require(len(sequence)>=target_dim,"Invalid embedding shape or value")
                raw_vectors[position]=sequence[:target_dim]
            else:
                require(len(sequence)==target_dim,"Invalid embedding shape or value")
                raw_vectors[position]=sequence
        self._resolved_dimensions=target_dim
        vectors=np.asarray(raw_vectors,dtype="<f4")
        norm=np.linalg.norm(vectors.astype(float),axis=1,keepdims=True)
        require(bool(np.isfinite(norm).all() and np.min(norm)>0 and
                     (native or np.max(np.abs(norm-1))<.005)),"Invalid local embedding norm")
        _remaining(end)
        return np.asarray(vectors/norm,dtype="<f4")

    def _long(self,text,end):
        # Follow the local tokenizer boundary and EOS pooling. Never use
        # byte or character estimates to eliminate part of a user's message.
        self._identify(end)
        self._identify(end,native=True)
        packet=self._request(end,dict(content=text,add_special=True,parse_special=True),native=True,tokenize=True)
        tokens=packet.get("tokens")
        require(type(tokens) is list and len(tokens)>0 and
                all(type(t) is int and t>=0 for t in tokens),"Invalid local tokenization")
        if self._eos_token_id is not None:
            require(len(tokens)>1 and tokens[-1]==self._eos_token_id,"Invalid local tokenization")
        if len(tokens)<=self._max_tokens:
            self._stats["fragments"]+=1
            return self._batch([text],end)[0]
        self._stats["split_rows"]+=1
        trailing_eos=self._eos_token_id if self._eos_token_id is not None else (tokens[-1] if len(tokens)>1 else None)
        data=tokens[:-1] if trailing_eos is not None else tokens
        step=self._max_tokens-1 if trailing_eos is not None else self._max_tokens
        result=None
        for offset in range(0,len(data),step):
            current=data[offset:offset+step]
            chunk_tokens=current+[trailing_eos] if trailing_eos is not None else current
            value=self._batch([chunk_tokens],end,native=True)[0]
            weighted=value.astype(float)*len(current)
            result=weighted if result is None else result+weighted
            self._stats["fragments"]+=1
        require(result is not None,"Invalid local tokenization")
        return result

    def _compute(self,texts,end):
        slots=[None]*len(texts)
        pending=[]
        capacity=0
        def emit(items):
            vectors=self._batch([text for _,text,_ in items],end)
            for (index,text,size),value in zip(items,vectors,strict=True):
                slots[index]=value.astype(float)*size
        for index,text in enumerate(texts):
            size=len(text.encode("utf8"))
            if pending and (capacity+size+4>BYTE_BUDGET+4 or len(pending)>=self._batch_size):
                emit(pending)
                capacity=0
                pending=[]
            if size>BYTE_BUDGET:
                slots[index]=self._long(text,end)
                continue
            self._stats["fragments"]+=1
            pending.append((index,text,1))
            capacity+=size+4
        if pending:
            emit(pending)
        result=np.stack(slots)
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
                dim=self._resolved_dimensions or DIMENSIONS
                return np.empty((0,dim),dtype="<f4")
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
