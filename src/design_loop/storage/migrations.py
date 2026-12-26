"""Numbered SQLite migrations for the project ledger."""

import sqlite3

from .errors import IntegrityError, LeaseError

MIGRATIONS = {
    1: """
CREATE TABLE projects(id TEXT PRIMARY KEY, name TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE branches(
 id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects,
 name TEXT NOT NULL, origin TEXT REFERENCES iterations, head TEXT REFERENCES iterations,
 UNIQUE(project,name));
CREATE TABLE runs(
 id TEXT PRIMARY KEY, branch TEXT NOT NULL REFERENCES branches,
 mode TEXT NOT NULL CHECK(mode IN ('supervised','autonomous','creative_director','research_only')),
 phase TEXT NOT NULL CHECK(phase IN ('INITIALIZED','PREPARING_FILE','DESIGNING','IMPLEMENTING',
     'AWAITING_CLARIFICATION','VERIFYING','TESTING','SYNTHESIZING','AWAITING_REVIEW',
     'FINALIZING','VALIDATING','COMPLETE')),
 status TEXT NOT NULL CHECK(status IN ('RUNNING','PAUSED','RETRY_PENDING','BLOCKED',
     'BUDGET_EXHAUSTED','RECOVERING','FAILED','CANCELLED','FINISHED')),
 revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0),
 return_to TEXT, config TEXT NOT NULL CHECK(json_valid(config)),
 spent INTEGER NOT NULL DEFAULT 0 CHECK(spent>=0), reserved INTEGER NOT NULL DEFAULT 0 CHECK(reserved>=0),
 selected TEXT REFERENCES iterations, reason TEXT, updated TEXT NOT NULL,
 CHECK(status<>'FINISHED' OR phase='COMPLETE'),
 CHECK(mode<>'research_only' OR phase<>'DESIGNING'));
CREATE TABLE iterations(
 id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES runs, branch TEXT NOT NULL REFERENCES branches,
 number INTEGER NOT NULL CHECK(number>0), parent TEXT REFERENCES iterations,
 source_file TEXT, paper_file TEXT, url TEXT, copy_status TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('reserved','working','frozen','quarantined')),
 git_commit TEXT, manifest TEXT REFERENCES documents, finalized TEXT,
 UNIQUE(branch,number), CHECK(parent IS NULL OR parent<>id),
 CHECK(state<>'frozen' OR (finalized IS NOT NULL AND manifest IS NOT NULL)));
CREATE UNIQUE INDEX managed_file ON iterations(paper_file)
 WHERE copy_status IN ('created','verified');
CREATE UNIQUE INDEX working_file ON iterations(branch) WHERE state IN ('reserved','working');
CREATE TRIGGER frozen_guard BEFORE UPDATE ON iterations WHEN OLD.state='frozen'
 BEGIN SELECT RAISE(ABORT,'frozen iteration'); END;
CREATE TRIGGER frozen_delete BEFORE DELETE ON iterations WHEN OLD.state='frozen'
 BEGIN SELECT RAISE(ABORT,'frozen iteration'); END;
CREATE TABLE controller_leases(
 project TEXT PRIMARY KEY REFERENCES projects, token TEXT NOT NULL, expires TEXT NOT NULL);
CREATE TABLE requests(
 id TEXT PRIMARY KEY, run TEXT REFERENCES runs, input_digest TEXT NOT NULL,
 receipt TEXT CHECK(receipt IS NULL OR json_valid(receipt)), at TEXT NOT NULL);
CREATE TABLE documents(
 id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES runs, iteration TEXT REFERENCES iterations,
 kind TEXT NOT NULL, logical_key TEXT NOT NULL, rev INTEGER NOT NULL CHECK(rev>0),
 author TEXT NOT NULL, body TEXT NOT NULL CHECK(json_valid(body)), created TEXT NOT NULL,
 UNIQUE(run,kind,logical_key,rev));
CREATE TABLE jobs(
 id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES runs, iteration TEXT REFERENCES iterations,
 op_key TEXT NOT NULL UNIQUE, owner TEXT NOT NULL, status TEXT NOT NULL,
 input_doc TEXT NOT NULL REFERENCES documents, output_doc TEXT REFERENCES documents,
 attempt INTEGER NOT NULL DEFAULT 0 CHECK(attempt>=0), lease_until TEXT, retry_at TEXT, error TEXT);
CREATE TABLE messages(
 id TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs, correlation TEXT NOT NULL,
 sender TEXT NOT NULL, recipient TEXT NOT NULL, kind TEXT NOT NULL,
 payload TEXT NOT NULL REFERENCES documents, sent TEXT NOT NULL, ack TEXT);
CREATE TABLE transitions(
 seq INTEGER PRIMARY KEY, run TEXT NOT NULL REFERENCES runs, rev INTEGER NOT NULL,
 before_state TEXT NOT NULL, after_state TEXT NOT NULL, actor TEXT NOT NULL,
 reason TEXT NOT NULL, evidence TEXT REFERENCES documents, at TEXT NOT NULL, UNIQUE(run,rev));
CREATE TABLE assignments(
 id TEXT PRIMARY KEY, iteration TEXT NOT NULL REFERENCES iterations, build TEXT NOT NULL,
 persona TEXT NOT NULL REFERENCES documents, scenario TEXT NOT NULL REFERENCES documents,
 cohort TEXT NOT NULL CHECK(cohort IN ('recurring','fresh','holdout')),
 device TEXT NOT NULL, UNIQUE(iteration,build,persona,scenario,cohort,device));
CREATE TABLE sessions(
 id TEXT PRIMARY KEY, assignment TEXT NOT NULL REFERENCES assignments, attempt INTEGER NOT NULL,
 outcome TEXT, counted INTEGER NOT NULL DEFAULT 0 CHECK(counted IN (0,1)),
 result TEXT REFERENCES documents, UNIQUE(assignment,attempt),
 CHECK(counted=0 OR (result IS NOT NULL AND outcome IS NOT NULL AND
 outcome IN ('verified','failed','abandoned','limit'))));
CREATE UNIQUE INDEX one_result ON sessions(assignment) WHERE counted=1;
CREATE TABLE events(
 session TEXT NOT NULL REFERENCES sessions, seq INTEGER NOT NULL, at TEXT NOT NULL,
 body TEXT NOT NULL CHECK(json_valid(body)), PRIMARY KEY(session,seq));
CREATE TABLE artifacts(
 id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES runs, iteration TEXT REFERENCES iterations,
 kind TEXT NOT NULL, path TEXT NOT NULL UNIQUE, digest TEXT NOT NULL, expires TEXT);
CREATE INDEX inbox ON messages(recipient,ack);
CREATE INDEX ready_jobs ON jobs(run,status,retry_at);
CREATE TABLE charges(
 id TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs, provider_ref TEXT UNIQUE,
 reserved INTEGER NOT NULL CHECK(reserved>=0), actual INTEGER CHECK(actual>=0),
 status TEXT NOT NULL CHECK(status IN ('reserved','settled','unknown','released')),
 CHECK(status<>'settled' OR actual IS NOT NULL));
""",
    2: """
CREATE TABLE effects(
 job TEXT PRIMARY KEY REFERENCES jobs, kind TEXT NOT NULL, target TEXT NOT NULL,
 intent TEXT NOT NULL CHECK(json_valid(intent)), attempt INTEGER NOT NULL CHECK(attempt>0),
 status TEXT NOT NULL CHECK(status IN ('pending','applied','absent','unknown')),
 receipt TEXT CHECK(receipt IS NULL OR json_valid(receipt)), created TEXT NOT NULL, updated TEXT NOT NULL);
CREATE TABLE effect_history(
 seq INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES effects(job), attempt INTEGER NOT NULL,
 status TEXT NOT NULL, receipt TEXT CHECK(receipt IS NULL OR json_valid(receipt)), at TEXT NOT NULL);
CREATE TABLE job_replies(
 seq INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs, attempt INTEGER NOT NULL,
 owner TEXT NOT NULL, output_doc TEXT REFERENCES documents,
 receipt TEXT CHECK(receipt IS NULL OR json_valid(receipt)),
 accepted INTEGER NOT NULL CHECK(accepted IN (0,1)), at TEXT NOT NULL);
CREATE UNIQUE INDEX accepted_reply ON job_replies(job) WHERE accepted=1;
CREATE TABLE artifact_expirations(
 artifact TEXT PRIMARY KEY REFERENCES artifacts, at TEXT NOT NULL);
CREATE TABLE session_invalidations(
 session TEXT PRIMARY KEY REFERENCES sessions, reason TEXT NOT NULL, at TEXT NOT NULL);

CREATE TRIGGER current_branch_origin BEFORE INSERT ON branches WHEN NEW.origin IS NOT NULL
 AND NOT EXISTS (
   SELECT 1 FROM iterations i JOIN branches b ON b.id=i.branch
   WHERE i.id=NEW.origin AND i.state='frozen' AND b.project=NEW.project
 )
 BEGIN SELECT RAISE(ABORT,'branch origin must be frozen in the project'); END;
CREATE TRIGGER empty_branch_head BEFORE INSERT ON branches WHEN NEW.head IS NOT NULL
 BEGIN SELECT RAISE(ABORT,'new branch head must be empty'); END;
CREATE TRIGGER branch_identity BEFORE UPDATE OF project,origin ON branches
 WHEN NEW.project IS NOT OLD.project OR NEW.origin IS NOT OLD.origin
 BEGIN SELECT RAISE(ABORT,'branch identity is immutable'); END;
CREATE TRIGGER advance_branch_head BEFORE UPDATE OF head ON branches
 WHEN NEW.head IS NOT OLD.head AND NOT EXISTS (
   SELECT 1 FROM iterations i
   WHERE i.id=NEW.head AND i.branch=OLD.id AND i.state='frozen'
     AND i.parent IS COALESCE(OLD.head,OLD.origin)
 )
 BEGIN SELECT RAISE(ABORT,'branch head must advance through a frozen child'); END;
CREATE TRIGGER iteration_scope BEFORE INSERT ON iterations
 WHEN NOT EXISTS (
   SELECT 1 FROM runs r JOIN branches b ON b.id=r.branch
   WHERE r.id=NEW.run AND r.branch=NEW.branch AND NEW.parent IS COALESCE(b.head,b.origin)
     AND (r.mode<>'research_only' OR NEW.copy_status='readonly')
 )
 BEGIN SELECT RAISE(ABORT,'iteration must use the run branch and its current frozen parent'); END;
CREATE TRIGGER iteration_identity BEFORE UPDATE OF run,branch,parent,number ON iterations
 WHEN NEW.run IS NOT OLD.run OR NEW.branch IS NOT OLD.branch OR NEW.parent IS NOT OLD.parent
   OR NEW.number IS NOT OLD.number
 BEGIN SELECT RAISE(ABORT,'iteration identity is immutable'); END;
CREATE TRIGGER iteration_research_write BEFORE UPDATE OF copy_status,paper_file ON iterations
 WHEN EXISTS (SELECT 1 FROM runs WHERE id=NEW.run AND mode='research_only')
   AND (NEW.copy_status<>'readonly' OR (NEW.paper_file IS NOT NULL AND NEW.paper_file IS NOT NEW.source_file))
 BEGIN SELECT RAISE(ABORT,'research iteration must refer to a read-only source'); END;
CREATE TRIGGER iteration_research_insert BEFORE INSERT ON iterations
 WHEN EXISTS (SELECT 1 FROM runs WHERE id=NEW.run AND mode='research_only')
   AND (NEW.copy_status<>'readonly' OR (NEW.paper_file IS NOT NULL AND NEW.paper_file IS NOT NEW.source_file))
 BEGIN SELECT RAISE(ABORT,'research iteration must refer to a read-only source'); END;
CREATE TRIGGER iteration_manifest BEFORE UPDATE OF state,manifest ON iterations
 WHEN NEW.state='frozen' AND NOT EXISTS (
   SELECT 1 FROM documents d WHERE d.id=NEW.manifest AND d.run=NEW.run AND d.iteration=NEW.id
 )
 BEGIN SELECT RAISE(ABORT,'frozen manifest must refer to the iteration'); END;
CREATE TRIGGER run_identity BEFORE UPDATE OF branch,mode ON runs
 WHEN NEW.branch IS NOT OLD.branch OR NEW.mode IS NOT OLD.mode
 BEGIN SELECT RAISE(ABORT,'run branch and mode are immutable'); END;

CREATE TRIGGER run_selection BEFORE UPDATE OF selected ON runs WHEN NEW.selected IS NOT NULL
 AND NOT EXISTS (
   SELECT 1 FROM iterations i JOIN branches b ON b.id=i.branch
   JOIN branches own ON own.id=NEW.branch
   WHERE i.id=NEW.selected AND b.project=own.project
 )
 BEGIN SELECT RAISE(ABORT,'selected iteration must belong to the project'); END;
CREATE TRIGGER run_initial_selection BEFORE INSERT ON runs WHEN NEW.selected IS NOT NULL
 AND NOT EXISTS (
   SELECT 1 FROM iterations i JOIN branches b ON b.id=i.branch
   JOIN branches own ON own.id=NEW.branch
   WHERE i.id=NEW.selected AND b.project=own.project
 )
 BEGIN SELECT RAISE(ABORT,'selected iteration must belong to the project'); END;

CREATE TRIGGER document_scope BEFORE INSERT ON documents WHEN NEW.iteration IS NOT NULL
 AND NOT EXISTS (
   SELECT 1 FROM iterations i JOIN branches b ON b.id=i.branch
   JOIN runs r ON r.id=NEW.run JOIN branches own ON own.id=r.branch
   WHERE i.id=NEW.iteration AND b.project=own.project
 )
 BEGIN SELECT RAISE(ABORT,'document iteration must belong to the project'); END;
CREATE TRIGGER job_scope BEFORE INSERT ON jobs
 WHEN NOT EXISTS (SELECT 1 FROM documents WHERE id=NEW.input_doc AND run=NEW.run)
 OR (NEW.iteration IS NOT NULL AND NOT EXISTS (
   SELECT 1 FROM iterations i JOIN branches b ON b.id=i.branch
   JOIN runs r ON r.id=NEW.run JOIN branches own ON own.id=r.branch
   WHERE i.id=NEW.iteration AND b.project=own.project
 ))
 BEGIN SELECT RAISE(ABORT,'job input must belong to the run and iteration to the project'); END;
CREATE TRIGGER job_output_scope BEFORE UPDATE OF output_doc ON jobs WHEN NEW.output_doc IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM documents WHERE id=NEW.output_doc AND run=NEW.run)
 BEGIN SELECT RAISE(ABORT,'job output must belong to the run'); END;
CREATE TRIGGER message_scope BEFORE INSERT ON messages WHEN NOT EXISTS (
   SELECT 1 FROM jobs j JOIN documents d ON d.run=j.run WHERE j.id=NEW.job AND d.id=NEW.payload
 )
 BEGIN SELECT RAISE(ABORT,'message envelope must belong to the run'); END;
CREATE TRIGGER transition_scope BEFORE INSERT ON transitions WHEN NEW.evidence IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM documents WHERE id=NEW.evidence AND run=NEW.run)
 BEGIN SELECT RAISE(ABORT,'transition evidence must belong to the run'); END;
CREATE TRIGGER artifact_scope BEFORE INSERT ON artifacts WHEN NEW.iteration IS NOT NULL
 AND NOT EXISTS (
   SELECT 1 FROM iterations i JOIN branches b ON b.id=i.branch
   JOIN runs r ON r.id=NEW.run JOIN branches own ON own.id=r.branch
   WHERE i.id=NEW.iteration AND b.project=own.project
 )
 BEGIN SELECT RAISE(ABORT,'artifact iteration must belong to the project'); END;
CREATE TRIGGER assignment_scope BEFORE INSERT ON assignments WHEN NOT EXISTS (
   SELECT 1 FROM iterations i JOIN branches b ON b.id=i.branch
   JOIN documents p ON p.id=NEW.persona JOIN runs pr ON pr.id=p.run JOIN branches pb ON pb.id=pr.branch
   JOIN documents s ON s.id=NEW.scenario JOIN runs sr ON sr.id=s.run JOIN branches sb ON sb.id=sr.branch
   WHERE i.id=NEW.iteration AND b.project=pb.project AND b.project=sb.project
 )
 BEGIN SELECT RAISE(ABORT,'assignment inputs must belong to the project'); END;
CREATE TRIGGER session_insert_scope BEFORE INSERT ON sessions WHEN NEW.result IS NOT NULL AND NOT EXISTS (
   SELECT 1 FROM assignments a JOIN iterations i ON i.id=a.iteration JOIN branches b ON b.id=i.branch
   JOIN documents d ON d.id=NEW.result JOIN runs r ON r.id=d.run JOIN branches rb ON rb.id=r.branch
   WHERE a.id=NEW.assignment AND b.project=rb.project
 )
 BEGIN SELECT RAISE(ABORT,'session result must belong to the project'); END;
CREATE TRIGGER session_update_scope BEFORE UPDATE OF result ON sessions
 WHEN NEW.result IS NOT NULL AND NOT EXISTS (
   SELECT 1 FROM assignments a JOIN iterations i ON i.id=a.iteration JOIN branches b ON b.id=i.branch
   JOIN documents d ON d.id=NEW.result JOIN runs r ON r.id=d.run JOIN branches rb ON rb.id=r.branch
   WHERE a.id=NEW.assignment AND b.project=rb.project
 )
 BEGIN SELECT RAISE(ABORT,'session result must belong to the project'); END;

CREATE TRIGGER counted_session_update BEFORE UPDATE ON sessions WHEN OLD.counted=1
 BEGIN SELECT RAISE(ABORT,'counted session is immutable'); END;
CREATE TRIGGER counted_session_delete BEFORE DELETE ON sessions WHEN OLD.counted=1
 BEGIN SELECT RAISE(ABORT,'counted session is immutable'); END;
CREATE TRIGGER documents_append_only BEFORE UPDATE ON documents
 BEGIN SELECT RAISE(ABORT,'documents are append-only'); END;
CREATE TRIGGER documents_no_delete BEFORE DELETE ON documents
 BEGIN SELECT RAISE(ABORT,'documents are append-only'); END;
CREATE TRIGGER transitions_append_only BEFORE UPDATE ON transitions
 BEGIN SELECT RAISE(ABORT,'transitions are append-only'); END;
CREATE TRIGGER transitions_no_delete BEFORE DELETE ON transitions
 BEGIN SELECT RAISE(ABORT,'transitions are append-only'); END;
CREATE TRIGGER events_append_only BEFORE UPDATE ON events
 BEGIN SELECT RAISE(ABORT,'events are append-only'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON events
 BEGIN SELECT RAISE(ABORT,'events are append-only'); END;
""",
    3: """
CREATE TABLE cli_receipts(
 id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES runs, fingerprint TEXT NOT NULL,
 response TEXT NOT NULL CHECK(json_valid(response)), code INTEGER NOT NULL);
CREATE TABLE control_requests(
 id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES runs, command TEXT NOT NULL CHECK(command IN ('pause','cancel')),
 reason TEXT NOT NULL, revision INTEGER NOT NULL, applied TEXT);
CREATE UNIQUE INDEX one_control_signal ON control_requests(run) WHERE applied IS NULL;
""",
    4: """
ALTER TABLE runs RENAME TO migration4_runs;
CREATE TABLE runs(
 id TEXT PRIMARY KEY, branch TEXT NOT NULL REFERENCES branches,
 mode TEXT NOT NULL CHECK(mode IN ('supervised','autonomous','creative_director','research_only')),
 phase TEXT NOT NULL CHECK(phase IN ('INITIALIZED','PREPARING_FILE','PREPARING_WORKSPACE',
     'DESIGNING','IMPLEMENTING','AWAITING_CLARIFICATION','VERIFYING','TESTING',
     'SYNTHESIZING','AWAITING_REVIEW','FINALIZING','VALIDATING','COMPLETE')),
 status TEXT NOT NULL CHECK(status IN ('RUNNING','PAUSED','RETRY_PENDING','BLOCKED',
     'BUDGET_EXHAUSTED','RECOVERING','FAILED','CANCELLED','FINISHED')),
 revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0),
 return_to TEXT, config TEXT NOT NULL CHECK(json_valid(config)),
 spent INTEGER NOT NULL DEFAULT 0 CHECK(spent>=0), reserved INTEGER NOT NULL DEFAULT 0 CHECK(reserved>=0),
 selected TEXT REFERENCES iterations, reason TEXT, updated TEXT NOT NULL,
 workflow_version INTEGER NOT NULL DEFAULT 2 CHECK(workflow_version IN (2,3)),
 legacy_readonly INTEGER NOT NULL DEFAULT 0 CHECK(legacy_readonly IN (0,1)),
 CHECK(status<>'FINISHED' OR phase='COMPLETE'),
 CHECK(mode<>'research_only' OR phase<>'DESIGNING'),
 CHECK(legacy_readonly=0 OR workflow_version=2),
 CHECK(phase<>'PREPARING_FILE' OR (workflow_version=2 AND legacy_readonly=0)),
 CHECK(phase<>'PREPARING_WORKSPACE' OR workflow_version=3 OR legacy_readonly=1));
INSERT INTO runs
 SELECT id,branch,mode,
   CASE phase WHEN 'PREPARING_FILE' THEN 'PREPARING_WORKSPACE' ELSE phase END,
   CASE WHEN status IN ('FAILED','CANCELLED','FINISHED') THEN status ELSE 'BLOCKED' END,
   revision + (phase='PREPARING_FILE' OR status NOT IN ('FAILED','CANCELLED','FINISHED')),
   CASE return_to WHEN 'PREPARING_FILE' THEN 'PREPARING_WORKSPACE' ELSE return_to END,
   config,spent,reserved,selected,
   CASE WHEN status IN ('FAILED','CANCELLED','FINISHED') THEN reason
     ELSE 'Legacy run held read-only. Verify its source and evidence before any new workspace run.' END,
   CASE WHEN phase='PREPARING_FILE' OR status NOT IN ('FAILED','CANCELLED','FINISHED')
     THEN strftime('%Y-%m-%dT%H:%M:%f+00:00','now') ELSE updated END,
   2,1
 FROM migration4_runs;
INSERT INTO transitions(run,rev,before_state,after_state,actor,reason,at)
 SELECT r.id,r.revision,json_object('phase',old.phase,'status',old.status),
   json_object('phase',r.phase,'status',r.status),'controller',
   'Schema 4 preserved the legacy run as read-only'
     || CASE WHEN old.reason IS NULL THEN '' ELSE '. Previous reason: ' || old.reason END,
   r.updated
 FROM runs r JOIN migration4_runs old ON old.id=r.id WHERE r.revision<>old.revision;
DROP TABLE migration4_runs;

CREATE TRIGGER run_identity BEFORE UPDATE OF branch,mode,workflow_version,legacy_readonly ON runs
 WHEN NEW.branch IS NOT OLD.branch OR NEW.mode IS NOT OLD.mode
   OR NEW.workflow_version IS NOT OLD.workflow_version OR NEW.legacy_readonly IS NOT OLD.legacy_readonly
 BEGIN SELECT RAISE(ABORT,'run identity is immutable'); END;
CREATE TRIGGER run_selection BEFORE UPDATE OF selected ON runs WHEN NEW.selected IS NOT NULL
 AND NOT EXISTS (
   SELECT 1 FROM iterations i JOIN branches b ON b.id=i.branch
   JOIN branches own ON own.id=NEW.branch
   WHERE i.id=NEW.selected AND b.project=own.project
 )
 BEGIN SELECT RAISE(ABORT,'selected iteration must belong to the project'); END;
CREATE TRIGGER run_initial_selection BEFORE INSERT ON runs WHEN NEW.selected IS NOT NULL
 AND NOT EXISTS (
   SELECT 1 FROM iterations i JOIN branches b ON b.id=i.branch
   JOIN branches own ON own.id=NEW.branch
   WHERE i.id=NEW.selected AND b.project=own.project
 )
 BEGIN SELECT RAISE(ABORT,'selected iteration must belong to the project'); END;
CREATE TRIGGER legacy_run_update BEFORE UPDATE ON runs WHEN OLD.legacy_readonly=1
 BEGIN SELECT RAISE(ABORT,'legacy run is read-only'); END;
CREATE TRIGGER legacy_run_delete BEFORE DELETE ON runs WHEN OLD.legacy_readonly=1
 BEGIN SELECT RAISE(ABORT,'legacy run is read-only'); END;
CREATE TRIGGER legacy_control_request BEFORE INSERT ON control_requests
 WHEN (SELECT legacy_readonly FROM runs WHERE id=NEW.run)=1
 BEGIN SELECT RAISE(ABORT,'legacy run is read-only'); END;
CREATE TRIGGER legacy_document_insert BEFORE INSERT ON documents
 WHEN (SELECT legacy_readonly FROM runs WHERE id=NEW.run)=1
 BEGIN SELECT RAISE(ABORT,'legacy run is read-only'); END;

ALTER TABLE iterations ADD COLUMN source_ref TEXT;
ALTER TABLE iterations ADD COLUMN base_commit TEXT;
ALTER TABLE iterations ADD COLUMN workspace_id TEXT;
ALTER TABLE iterations ADD COLUMN access TEXT CHECK(access IN ('authoring','readonly'));
CREATE UNIQUE INDEX unique_workspace ON iterations(workspace_id) WHERE workspace_id IS NOT NULL;
CREATE TRIGGER legacy_iteration_insert BEFORE INSERT ON iterations
 WHEN (SELECT legacy_readonly FROM runs WHERE id=NEW.run)=1
 BEGIN SELECT RAISE(ABORT,'legacy run is read-only'); END;
CREATE TRIGGER legacy_iteration_update BEFORE UPDATE ON iterations
 WHEN (SELECT legacy_readonly FROM runs WHERE id=OLD.run)=1
 BEGIN SELECT RAISE(ABORT,'legacy run is read-only'); END;
CREATE TRIGGER legacy_iteration_delete BEFORE DELETE ON iterations
 WHEN (SELECT legacy_readonly FROM runs WHERE id=OLD.run)=1
 BEGIN SELECT RAISE(ABORT,'legacy run is read-only'); END;

CREATE TRIGGER workspace_iteration_insert BEFORE INSERT ON iterations
 WHEN (SELECT workflow_version FROM runs WHERE id=NEW.run)=3
 AND (
   NEW.state<>'reserved' OR NEW.workspace_id IS NOT NULL
   OR NEW.source_file IS NOT NULL OR NEW.paper_file IS NOT NULL OR NEW.url IS NOT NULL
   OR NEW.base_commit IS NULL OR length(NEW.base_commit) NOT IN (40,64)
   OR NEW.base_commit GLOB '*[^0-9a-f]*'
   OR NEW.access IS NOT CASE (SELECT mode FROM runs WHERE id=NEW.run)
     WHEN 'research_only' THEN 'readonly' ELSE 'authoring' END
   OR (NEW.access='readonly' AND (NEW.source_ref IS NULL OR length(trim(NEW.source_ref))=0))
   OR (NEW.parent IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM iterations p JOIN runs r ON r.id=p.run
       WHERE p.id=NEW.parent AND p.state='frozen' AND r.workflow_version=3
         AND p.git_commit=NEW.base_commit
   ))
 )
 BEGIN SELECT RAISE(ABORT,'invalid workspace iteration or unverified parent'); END;
CREATE TRIGGER workspace_iteration_update BEFORE UPDATE ON iterations
 WHEN (SELECT workflow_version FROM runs WHERE id=OLD.run)=3
 AND (
   NEW.source_ref IS NOT OLD.source_ref OR NEW.base_commit IS NOT OLD.base_commit
   OR NEW.access IS NOT OLD.access OR NEW.source_file IS NOT OLD.source_file
   OR NEW.paper_file IS NOT OLD.paper_file OR NEW.url IS NOT OLD.url
   OR NEW.copy_status IS NOT OLD.copy_status
   OR (OLD.workspace_id IS NOT NULL AND NEW.workspace_id IS NOT OLD.workspace_id)
   OR (NEW.state IN ('working','frozen') AND (NEW.workspace_id IS NULL OR length(trim(NEW.workspace_id))=0))
   OR (NEW.state='frozen' AND (
     OLD.state<>'working' OR NEW.git_commit IS NULL OR length(NEW.git_commit) NOT IN (40,64)
     OR NEW.git_commit GLOB '*[^0-9a-f]*'
   ))
 )
 BEGIN SELECT RAISE(ABORT,'workspace identity is immutable and freeze requires a verified commit'); END;
""",
}


def migrate(conn: sqlite3.Connection) -> None:
    latest = max(MIGRATIONS)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == latest:
        return
    # Rebuilding a referenced table requires disabling enforcement before BEGIN.
    # Keep dependent table and trigger references pointing at the canonical name.
    rebuild = version < 4 <= latest
    if conn.in_transaction:
        raise ValueError("ledger migrations require their own transaction")
    if rebuild:
        foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        legacy_rename = conn.execute("PRAGMA legacy_alter_table").fetchone()[0]
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("PRAGMA legacy_alter_table=ON")
    try:
        conn.execute("BEGIN IMMEDIATE")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > latest:
            raise ValueError(f"ledger schema {version} is newer than this controller")
        for number in range(version + 1, latest + 1):
            if (
                number == 4
                and conn.execute(
                    "SELECT 1 FROM controller_leases WHERE julianday(expires)>julianday('now')"
                ).fetchone()
            ):
                raise LeaseError(
                    "stop the active legacy controller before migrating its ledger"
                )
            statement = ""
            for line in MIGRATIONS[number].splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    conn.execute(statement)
                    statement = ""
            if statement.strip():
                raise ValueError(
                    f"migration {number} ended with an incomplete statement"
                )
            conn.execute(f"PRAGMA user_version={number}")
        if rebuild and conn.execute("PRAGMA foreign_key_check").fetchone():
            raise IntegrityError("ledger migration failed foreign key validation")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        if rebuild:
            conn.execute(f"PRAGMA legacy_alter_table={legacy_rename}")
            conn.execute(f"PRAGMA foreign_keys={foreign_keys}")
