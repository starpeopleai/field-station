"""A confirmed track can arrive after its detection is already in the review queue."""
from contextlib import closing
import json
import sqlite3


def save(data,key,prediction):
    with closing(sqlite3.connect(data/'satellite-motion.sqlite',timeout=2)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS confirmed (id TEXT PRIMARY KEY, prediction TEXT NOT NULL)')
        db.execute('INSERT OR IGNORE INTO confirmed VALUES (?,?)',(key,json.dumps(prediction,allow_nan=False)))


def apply(data,rows):
    path=data/'satellite-motion.sqlite'
    confirmed={}
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='confirmed'").fetchone():
                confirmed=dict(db.execute('SELECT id,prediction FROM confirmed'))
    for key,row in rows.items():
        if key in confirmed:
            rows[key]=dict(row,satellite_prediction=json.loads(confirmed[key]))
        elif (row.get('satellite_prediction') or {}).get('suggested'):
            rows[key]=dict(row,satellite_prediction=None)
