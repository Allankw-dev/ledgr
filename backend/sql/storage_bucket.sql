-- Creates the PRIVATE Supabase Storage bucket that chat photos and files live in.
--
-- Run once in the Supabase SQL Editor (it runs as the owner). Safe to re-run: it only ever makes the bucket private
-- and resets its size cap. Then set SUPABASE_URL and SUPABASE_SERVICE_KEY on the API server.
--
-- * Private: no public URLs. Group-chat files are handed out only as short-lived signed links, after the API checks
--   the caller is in the class group. Private-chat files are encrypted before upload and only ever streamed by the API.
-- * No storage.objects policies are needed. Only the API touches the bucket, with the service key, and the public
--   (anon / authenticated) roles get nothing.
-- * 11 MiB cap = MAX_UPLOAD_MB (10) plus room for the encryption overhead on private-chat files. Raise it if you
--   raise MAX_UPLOAD_MB.
-- * If you changed SUPABASE_STORAGE_BUCKET, use that name instead of 'chat-attachments' (both places).

INSERT INTO storage.buckets (id, name, public, file_size_limit)
VALUES ('chat-attachments', 'chat-attachments', false, 11534336)
ON CONFLICT (id) DO UPDATE SET public = false, file_size_limit = EXCLUDED.file_size_limit;
