"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

from app.seed import SEED_ROWS


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield records
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)

    @contextmanager
    def module_records(self, module):
        """取得某模块的可变记录列表并在退出时持久化。

        若当前线程已在另一个模块的 ``edit`` 事务中，则复用同一连接与事务，
        跨模块（租约登记 -> 额度结算单 -> 配额台账）的写入因此原子提交；
        否则为该模块单独开启一个写事务。
        """
        active = self.active.get()
        if active is not None and active[1] == module:
            yield active[2]
            return
        if active is not None:
            db = active[0]
            records = self.read(db, module)
            try:
                yield records
            except Exception:
                raise
            else:
                db.execute(
                    "INSERT INTO modules(name, records) VALUES (?, ?) "
                    "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
                    (module, json.dumps(records, ensure_ascii=False)),
                )
            return
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield records
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)

    def save_records(self, module: str, records: list[dict[str, Any]]) -> None:
        """直接持久化一个模块的记录；活动事务内则写入同一事务。"""
        payload = json.dumps(records, ensure_ascii=False)
        active = self.active.get()
        if active is not None:
            db, current, _records = active
            if current == module:
                return
            db.execute(
                "INSERT INTO modules(name, records) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
                (module, payload),
            )
            return
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO modules(name, records) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
                (module, payload),
            )

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
