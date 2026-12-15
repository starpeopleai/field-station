"""Read ordered native results across immutable partitions and the live database."""
import heapq,itertools,sqlite3
from contextlib import closing
from pathlib import Path

class History:
    def __init__(self,path):self.path=Path(path);self.connections=[]
    def close(self):
        for db in self.connections:db.close()
        self.connections=[]

    def _databases(self):
        # Read the live DB before enumerating partitions. During rollover,
        # this sees either the original rows or the published shard.
        yield sqlite3.connect(self.path.as_uri()+'?mode=ro',uri=True,timeout=5)
        for p in sorted((self.path.parent/'partitions').glob('*.sqlite')):
            if p.is_symlink():raise ValueError('Unsafe recognition partition')
            yield sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=5)

    def pts_bounds(self, generation):
        """Read both ends of the frame_time index in one snapshot per database."""
        self.close()
        # Separate LIMITs allow two index seeks instead of a combined MIN/MAX scan.
        sql = """SELECT pts, (SELECT pts FROM frames WHERE generation=?1
                              ORDER BY pts DESC LIMIT 1)
                 FROM frames WHERE generation=?1 ORDER BY pts LIMIT 1"""
        bounds = None
        for db in self._databases():
            with closing(db):
                row = db.execute(sql, (generation,)).fetchone()
            if row is not None:
                first, last = row
                bounds = row if bounds is None else (min(bounds[0], first), max(bounds[1], last))
        return bounds

    def execute(self,sql,params=()):
        self.close();cursors=[]
        for db in self._databases():
            cursor=db.execute(sql,params);first=cursor.fetchone()
            if first is None:db.close();continue
            if 'SELECT pts ' in sql:
                cursors.append(iter([first]));db.close();continue
            self.connections.append(db);cursors.append(itertools.chain([first],cursor))
        if 'SELECT pts ' in sql:
            values=[r[0] for c in cursors if (r:=next(c,None)) is not None]
            return Rows(iter([] if not values else [(max(values) if 'DESC' in sql else min(values),)]))
        def merged():
            previous=None
            for row in heapq.merge(*cursors,key=lambda r:r[0]):
                if row[0]!=previous:yield row;previous=row[0]
        return Rows(merged())
class Rows:
    def __init__(self,rows):self.rows=iter(rows)
    def __iter__(self):return self.rows
    def fetchone(self):return next(self.rows,None)
