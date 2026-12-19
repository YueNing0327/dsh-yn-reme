"""Portable BM25 over complete, authorized transaction components."""
from __future__ import annotations

from collections import Counter,defaultdict
from math import fsum, log
import re
import unicodedata

from .records import Snapshot, require, validated


_WORD = re.compile(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+(?:[-_][^\W_\u3400-\u9fff]+)*")
_HAN = re.compile(r"[\u3400-\u9fff]")
_FUNCTION = frozenset(("什么","怎么","多少","时候","这个","那个","what","where","when",
                      "which","the","for","are","was","will","with","from","you","my","is","it"))


def terms(text):
    for word in _WORD.findall(unicodedata.normalize("NFKC", text).casefold()):
        if _HAN.match(word):
            for i in range(len(word)-1):
                term = word[i:i+2]
                if term not in _FUNCTION:
                    yield term
        elif word not in _FUNCTION:
            yield word


def groups(records):
    """Use only validated target pointers; an identical title does not join records."""
    adjacency = defaultdict(list)
    lookup = {}
    for node in records:
        key = node["id"]
        lookup[key] = node
        for parent in node["target"]:
            if parent is not None:
                adjacency[key].append(parent)
                adjacency[parent].append(key)
    seen = set()
    for key in lookup:
        if key in seen:
            continue
        pending, members = [key], []
        while pending:
            identity = pending.pop()
            if identity in seen:
                continue
            seen.add(identity)
            members.append(lookup[identity])
            pending.extend(adjacency[identity])
        yield sorted(members, key=lambda node:(node["publish_seq"],node["id"]))


def ranked(question, records):
    require(type(question) is str and bool(question.strip()), "a query is required")
    query = set(terms(question))
    material, frequency = [], Counter()
    total_length = 0
    population = 0
    for group in groups(records):
        population += 1
        count = Counter(terms("\n".join([group[0]["item"],*(node["text"] for node in group)])))
        length = count.total()
        total_length += length
        overlap = {term:count[term] for term in sorted(query & count.keys())}
        if not overlap:
            continue
        frequency.update(overlap.keys())
        material.append((group, length, overlap))
    average = max(total_length / max(1,population), 1.0)
    def score(row):
        group,length,overlap=row
        normalizer = 1.5*(0.25+0.75*length/average)
        value = fsum(log(1 + (population - frequency[word] + 0.5)/(frequency[word] + 0.5))
                     * (2.5*count)/(count + normalizer) for word,count in overlap.items())
        return -value,group[0]["publish_seq"],group[0]["id"]
    ordered = [group for group,_,_ in sorted(material,key=score)[:10]]
    return dict(nodes=records,summary_groups=[[row["id"] for row in group] for group in ordered],
                summary=list(dict.fromkeys(n for group in ordered for row in group for n in row["source_ids"])))


def rank_records(packet, records):
    """Return three fields accepted by the reader; never return generated prose as evidence."""
    snapshot = Snapshot(packet)
    result = ranked(packet.get("question"), validated(snapshot,records))
    snapshot.check_live(packet)
    return result
