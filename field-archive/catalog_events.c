/* Journal macOS filesystem changes before advancing the replay cursor. */
#include <CoreServices/CoreServices.h>
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static sqlite3 *db;
static const char *root;
static sqlite3_stmt *change, *cursor, *rescan;

static void sql(const char *statement) {
    if (sqlite3_exec(db, statement, NULL, NULL, NULL) != SQLITE_OK) {
        fprintf(stderr, "Catalog event journal: %s\n", sqlite3_errmsg(db));
        exit(1);
    }
}
static void step(sqlite3_stmt *s) {
    if (sqlite3_step(s) != SQLITE_DONE) exit(1);
    sqlite3_reset(s);
}
static void prepare(const char *sqltext, sqlite3_stmt **out) {
    if (sqlite3_prepare_v2(db, sqltext, -1, out, NULL) != SQLITE_OK) exit(1);
}
static void receive(ConstFSEventStreamRef stream, void *ctx, size_t count,
                    void *paths, const FSEventStreamEventFlags flags[],
                    const FSEventStreamEventId ids[]) {
    char **names = (char **)paths;
    size_t prefix = strlen(root);
    sql("BEGIN IMMEDIATE");
    for (size_t i=0; i<count; ++i) {
        if (getenv("CATALOG_EVENT_TRACE")) fprintf(stderr,"%llu %x %s\n",
            (unsigned long long)ids[i],flags[i],names[i]);
        if (flags[i] & (kFSEventStreamEventFlagMustScanSubDirs | kFSEventStreamEventFlagUserDropped |
                        kFSEventStreamEventFlagKernelDropped | kFSEventStreamEventFlagRootChanged | kFSEventStreamEventFlagEventIdsWrapped)) {
            sqlite3_bind_int64(rescan,1,(sqlite3_int64)ids[i]); step(rescan);
        }
        if (strncmp(names[i],root,prefix)==0 && names[i][prefix]=='/') {
            sqlite3_bind_text(change,1,names[i]+prefix+1,-1,SQLITE_TRANSIENT);
            sqlite3_bind_int64(change,2,(sqlite3_int64)ids[i]); step(change);
        }
        if (ids[i]) {sqlite3_bind_int64(cursor,1,(sqlite3_int64)ids[i]); step(cursor);}
    }
    sql("COMMIT");
}
int main(int argc,char **argv) {
    if (argc==3 && strcmp(argv[1],"--sync")==0) {
        if (sync_volume_np(argv[2],SYNC_VOLUME_FULLSYNC | SYNC_VOLUME_WAIT)==0) return 0;
        perror("Catalog volume sync");
        return 1;
    }
    if (argc!=3 || sqlite3_open(argv[2],&db)!=SQLITE_OK) return 1;
    root=argv[1];
    sqlite3_busy_timeout(db,10000);
    sql("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;"
        "CREATE TABLE IF NOT EXISTS changes(path TEXT PRIMARY KEY,seq INTEGER NOT NULL);"
        "CREATE INDEX IF NOT EXISTS change_seq ON changes(seq);"
        "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value INTEGER NOT NULL);");
    prepare("INSERT OR REPLACE INTO changes VALUES(?,?)",&change);
    prepare("INSERT OR REPLACE INTO meta VALUES('cursor',?)",&cursor);
    prepare("INSERT OR REPLACE INTO meta VALUES('rescan',?)",&rescan);
    sqlite3_stmt *read;
    prepare("SELECT value FROM meta WHERE key='cursor'",&read);
    FSEventStreamEventId since=sqlite3_step(read)==SQLITE_ROW ?
        (FSEventStreamEventId)sqlite3_column_int64(read,0) : FSEventsGetCurrentEventId();
    sqlite3_finalize(read);
    FSEventStreamEventId current=FSEventsGetCurrentEventId();
    if (!since || since>current) {
        sqlite3_bind_int64(rescan,1,(sqlite3_int64)current);
        step(rescan);
        since=current;
    }
    sqlite3_bind_int64(cursor,1,(sqlite3_int64)since);
    step(cursor);
    CFStringRef path=CFStringCreateWithCString(NULL,root,kCFStringEncodingUTF8);
    CFArrayRef watched=CFArrayCreate(NULL,(const void **)&path,1,&kCFTypeArrayCallBacks);
    FSEventStreamRef stream=FSEventStreamCreate(NULL,receive,NULL,watched,since,1.0,
        kFSEventStreamCreateFlagFileEvents | kFSEventStreamCreateFlagWatchRoot | kFSEventStreamCreateFlagNoDefer);
    if (!stream) return 1;
    FSEventStreamScheduleWithRunLoop(stream,CFRunLoopGetCurrent(),kCFRunLoopDefaultMode);
    if (!FSEventStreamStart(stream)) return 1;
    printf("ready\n"); fflush(stdout);
    CFRunLoopRun();
    return 0;
}
