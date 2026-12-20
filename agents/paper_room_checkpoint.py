"""Local checkpoints of the exact observer, poll log and recorded vote histories."""
from hashlib import sha256
import re

from agents.historical_ohlcv_quality_v244 import MAX_BARS


class SessionPrefix:
    """Check a fresh read against the last verified log prefixes."""

    def __init__(self, previous):
        self.previous = previous
        self.vote_head = previous.get("votes")
        self.streams = {}

    def append(self, name, content):
        # Observation digests have fixed width. Poll lines include the newline.
        if name not in self.streams:
            self.streams[name] = (0, sha256())
        count, digest = self.streams[name]
        digest.update(content)
        count += 1
        if name in self.previous:
            size, expected = self.previous[name]
            if count == size and digest.digest() != expected:
                raise ValueError("SESSION_HISTORY_CHANGED")
        self.streams[name] = count, digest

    def checkpoint(self):
        for name, (size, _) in self.previous.items():
            if name == "votes":
                continue
            if name not in self.streams or self.streams[name][0] < size:
                raise ValueError("SESSION_HISTORY_SHORTENED")
        result = {name: (size, digest.digest()) for name, (size, digest) in self.streams.items()}
        if self.vote_head is not None:
            result["votes"] = self.vote_head
        return result


def encode_checkpoint(state):
    """Only export complete, verified checkpoints. No path or secret material."""
    observations, polls, votes = (state[k] for k in ("observations","polls","votes"))
    return ".".join(("sb1",str(observations[0]),observations[1].hex(),
                     str(polls[0]),polls[1].hex(),str(votes[0]),votes[1]))


def parse_checkpoint(value):
    if not re.fullmatch(r"sb1(?:\.[1-9][0-9]{0,4}\.[0-9a-f]{64}){3}",value):
        raise ValueError("INVALID_SESSION_CHECKPOINT")
    _,o,od,p,pd,v,vd = value.split(".")
    if not (int(v) <= int(o) <= MAX_BARS and int(o) <= int(p) <= MAX_BARS*4):
        raise ValueError("INVALID_SESSION_CHECKPOINT")
    return {"observations":(int(o),bytes.fromhex(od)),"polls":(int(p),bytes.fromhex(pd)),
            "votes":(int(v),vd)}


def encode_reference_checkpoint(state):
    """Bind the reference book and all poll attempts without claiming a vote history."""
    observations, polls = state["observations"], state["polls"]
    return ".".join(("ref1",str(observations[0]),observations[1].hex(),
                     str(polls[0]),polls[1].hex()))


def parse_reference_checkpoint(value):
    if not isinstance(value,str) or not re.fullmatch(r"ref1(?:\.[1-9][0-9]{0,4}\.[0-9a-f]{64}){2}",value):
        raise ValueError("INVALID_REFERENCE_CHECKPOINT")
    _,o,od,p,pd = value.split(".")
    if not (int(o) <= MAX_BARS and int(o) <= int(p) <= MAX_BARS*4):
        raise ValueError("INVALID_REFERENCE_CHECKPOINT")
    return {"observations":(int(o),bytes.fromhex(od)),"polls":(int(p),bytes.fromhex(pd))}


def encode_supervision_checkpoint(state, session):
    """Bind a selected session to the exact bytes of a shared receipt log."""
    count,digest = state["supervision"]
    return ".".join(("sup1",sha256(session.encode()).hexdigest(),str(count),digest.hex()))


def parse_supervision_checkpoint(value, session):
    if not isinstance(value,str) or not re.fullmatch(r"sup1\.[0-9a-f]{64}\.[1-9][0-9]{0,4}\.[0-9a-f]{64}",value):
        raise ValueError("INVALID_SUPERVISION_CHECKPOINT")
    _,label,count,digest = value.split(".")
    if label!=sha256(session.encode()).hexdigest() or int(count)>MAX_BARS*4:
        raise ValueError("INVALID_SUPERVISION_CHECKPOINT")
    return {"supervision":(int(count),bytes.fromhex(digest))}
