"""Canonical identities and durable evidence for signature approval."""

from dataclasses import dataclass
from hashlib import sha256
import json

from .imposition import Signature, Stocks, impose_signature, validate_capacity
from .manuscript import identifier, read_pages


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def fingerprint(signature):
    return sha256(canonical(signature.snapshot())).hexdigest()


def restore_signature(snapshot):
    pages = read_pages(snapshot["pages"])
    stocks = Stocks.read(snapshot["stocks"])
    capacity = validate_capacity(snapshot["capacity"])
    number, first = snapshot["number"], snapshot["first"]
    if type(number) is not int or number < 1 or first != (number - 1) * capacity + 1:
        raise ValueError("Invalid approved signature position")
    if len(pages) > capacity:
        raise ValueError("Approved signature exceeds capacity")
    return impose_signature(number, first, pages, stocks, capacity)


@dataclass(frozen=True)
class Approval:
    signature: Signature
    signer: str
    digest: str

    @classmethod
    def sign(cls, signature, signer):
        return cls(signature, identifier(signer, "signer"), fingerprint(signature))

    @classmethod
    def read(cls, record):
        signature = restore_signature(record["snapshot"])
        approval = cls.sign(signature, record["signer"])
        if canonical(signature.snapshot()) != canonical(record["snapshot"]) or approval.digest != record["digest"]:
            raise ValueError("Invalid approved layout or fingerprint")
        return approval

    @classmethod
    def migrate_v1(cls, record):
        snapshot = record["snapshot"]
        stock = snapshot["stock"]
        migrated = {
            "number": snapshot["number"], "first": snapshot["first"], "capacity": snapshot["capacity"],
            "stocks": {"cover": stock, "body": stock},
            "pages": snapshot["pages"],
            "sheets": [
                {"number": sheet["number"], "stock": stock,
                 "front": sheet["front"], "back": sheet["back"]}
                for sheet in snapshot["sheets"]
            ],
        }
        signature = restore_signature(migrated)
        if canonical(signature.snapshot()) != canonical(migrated):
            raise ValueError("Invalid approved layout or fingerprint")
        return cls.sign(signature, record["signer"])

    def record(self):
        return {"signer": self.signer, "digest": self.digest, "snapshot": self.signature.snapshot()}


def current_approval(signature, history):
    digest = fingerprint(signature)
    return next((approval for approval in reversed(history) if approval.digest == digest), None)
