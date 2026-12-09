-- Allow-list cold start: a Google account that finishes sign-in but is not on
-- the allow-list is recorded as a disabled *candidate* row, so an operator can
-- see the waiting account's sub/email and approve it without asking the user
-- for their sub out-of-band.
-- candidate=1  captured automatically from a denied sign-in (pending review)
-- candidate=0  admin-managed row (approved, explicitly disabled, or env-granted)
ALTER TABLE oauth_authorized_subjects ADD COLUMN candidate INTEGER NOT NULL DEFAULT 0;
