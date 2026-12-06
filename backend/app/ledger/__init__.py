"""Double-entry, append-only, hash-chained ledger.

- domain.py  : pure logic (validation, canonical JSON, hashing). No database.
- models.py  : SQLAlchemy tables.
- service.py : the only write path (post_entry + fund/hold/settle/release/reverse).
- verify.py  : chain verification and daily anchors.
"""
