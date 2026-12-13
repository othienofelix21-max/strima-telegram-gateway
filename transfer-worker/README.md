# STRIMA Telegram-to-Bunny transfer worker

This is a **draft** worker for the existing transfer queue. It is not enabled
in production. Do not deploy it over the existing playback gateway.

The worker reads source video ranges from the already-running STRIMA Telegram
gateway and uploads them to Bunny Stream using resumable TUS requests. It
records the provider video ID, upload URL, progress and lease in the private
transfer tables. A lost response while creating a Bunny object or upload
session is sent for review rather than automatically creating a second one.

Before activation, the following work remains:

- Connect a dedicated, always-running worker service and securely provision its
  Supabase service credential and the selected Bunny Stream library API key.
- Apply and verify `worker_rpc.sql`; it is not yet applied to production.
- Implement and test owner-controlled Start, including single-batch semantics
  when continuous mode is off, and enforce any configured storage limit.
- Reconcile existing Bunny library videos with STRIMA records before starting
  bulk uploads. Title matching is a conservative warning, not proof of identity.
- Test a short authorized video end to end, including interruption/resume.
- Verify the actual Android and desktop playback paths and add an atomic,
  reversible promotion of a verified Bunny copy. Until that is implemented,
  this worker sends a verified copy to **needs review** and does not alter
  the existing playback URL or video-asset records.
- Confirm queue eligibility using the existing per-movie rights records.

The worker needs server-side environment variables `SUPABASE_URL`,
`SUPABASE_SERVICE_ROLE_KEY`, `BUNNY_STREAM_API_KEY`,
`BUNNY_STREAM_LIBRARY_ID`, `STRIMA_GATEWAY_URL`,
`STRIMA_GATEWAY_CHANNEL_ID`, and `BUNNY_STREAM_PLAYBACK_HOST`.
Never put their values in this repository or browser-side code.

Run the isolated orchestration tests with:

```sh
python -m unittest -v test_transfer_worker.py
```
