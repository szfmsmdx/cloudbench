"""Recover client output spans from the original per-event observations, once."""
import json
import math


def recover(row):
    n, first, end, count, raw = row
    if first is None or end is None or count is None or count < 0:
        return None, None
    gaps = json.loads(raw) if raw else []
    if len(gaps) != count or any(not math.isfinite(g) or g < 0 for g in gaps):
        return None, None
    span = math.fsum(gaps)
    tail = end - first - span
    # Stored endpoints are rounded to .01 ms and individual gaps to .001 ms.
    if tail < -(.011 + .0005 * count):
        return None, None
    return (round(span / (n - 1), 2) if count and n and n > 1 else None,
            round(max(0, tail), 2))


def migrate(db):
    if 'stream_tail_ms' in {r[1] for r in db.execute('PRAGMA table_info(samples)')}:
        return
    db.execute('BEGIN IMMEDIATE')
    try:
        db.execute('ALTER TABLE samples ADD COLUMN stream_tail_ms REAL')
        cur = db.execute('SELECT rowid,status,completion_tokens,ttft_ms,e2e_ms,itl_count,itl_gaps_json FROM samples')
        while rows := cur.fetchmany(128):
            db.executemany('UPDATE samples SET tpot_ms=?,stream_tail_ms=? WHERE rowid=?',
                           [(*(recover(r[2:]) if r[1] == 'ok' else (None, None)), r[0]) for r in rows])
        db.commit()
    except BaseException:
        db.rollback()
        raise
