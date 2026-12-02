"""Project state, current proofs and workbench persistence."""

from dataclasses import asdict
import json
import os
from pathlib import Path
import tempfile

from .imposition import Stock, Stocks, plan, trim_fits
from .manuscript import identifier, read_pages, substitute
from .proofs import Approval, current_approval, fingerprint


def atomic_write(path, payload):
    path = Path(path)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            pending = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


class Job:
    def __init__(self, name, pages, stocks, capacity, history=(), active=()):
        self.name = identifier(name, "job name")
        self.pages, self.stocks, self.capacity = pages, stocks, capacity
        self.layout = plan(pages, stocks, capacity)
        self.history = tuple(history)
        self.active = frozenset(active)
        evidence = {approval.digest for approval in self.history}
        available = {fingerprint(signature) for signature in self.layout}
        if not self.active <= evidence & available:
            raise ValueError("Active approvals must match the current layout and its history")

    @classmethod
    def read(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        version = data["format"]
        if type(version) is not int or version not in (1, 2):
            raise ValueError("Unsupported FolioImpose project format")
        if version == 1:
            stocks = Stocks.uniform(Stock.read(data["stock"]))
            history, replaced = [], {}
            for item in data["history"]:
                approval = Approval.migrate_v1(item)
                replaced[item["digest"]] = approval.digest
                history.append(approval)
            try:
                active = [replaced[digest] for digest in data["active"]]
            except KeyError:
                raise ValueError("Active approvals must match the signed history") from None
            return cls(data["name"], read_pages(data["pages"]), stocks, data["capacity"], history, active)
        return cls(
            data["name"], read_pages(data["pages"]), Stocks.read(data["stocks"]),
            data["capacity"], (Approval.read(item) for item in data["history"]), data["active"],
        )

    def record(self):
        return {
            "format": 2, "name": self.name, "pages": [page.record() for page in self.pages],
            "stocks": asdict(self.stocks), "capacity": self.capacity,
            "history": [approval.record() for approval in self.history], "active": sorted(self.active),
        }

    def save(self, path):
        atomic_write(path, (json.dumps(self.record(), ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    def replan(self, pages, stocks, capacity):
        layout = plan(pages, stocks, capacity)
        active = self.active & {fingerprint(signature) for signature in layout}
        self.pages, self.stocks, self.capacity, self.layout, self.active = pages, stocks, capacity, layout, active

    def replace_page(self, target, replacement):
        self.replan(substitute(self.pages, target, replacement), self.stocks, self.capacity)

    def configure(self, stocks, capacity):
        self.replan(self.pages, stocks, capacity)

    def sign(self, number, signer):
        if not 1 <= number <= len(self.layout):
            raise ValueError("Unknown signature number")
        signature = self.layout[number - 1]
        if any(not trim_fits(p, sheet.stock) for sheet in signature.sheets for p in (*sheet.front, *sheet.back)):
            raise ValueError("Resolve trim violations before signing")
        approval = Approval.sign(signature, signer)
        self.history += (approval,)
        self.active |= {approval.digest}
        return approval

    def approval_for(self, signature):
        if fingerprint(signature) in self.active:
            return current_approval(signature, self.history)
        return None
