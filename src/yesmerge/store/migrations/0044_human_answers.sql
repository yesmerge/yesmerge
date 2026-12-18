-- The human's answers that `yesmerge answer` posted for a worker, one row per posted comment. The
-- agents' account posts the comment, so only this row proves that the comment quotes a message
-- that the human typed: the command checked the quote against the transcript before the post. A
-- row holds the whole message, without the cut of the approval tables, and the comment's text as
-- GitHub held it after the post, which a reader compares with the comment's text of the moment.
CREATE TABLE human_answers (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id),
    number INTEGER NOT NULL CHECK (number > 0),
    comment_id INTEGER NOT NULL UNIQUE,
    said_at TEXT NOT NULL,
    words TEXT NOT NULL CHECK (words != ''),
    said_in_session TEXT NOT NULL CHECK (said_in_session != ''),
    body TEXT NOT NULL CHECK (body != ''),
    recorded_at TEXT NOT NULL
) STRICT;
