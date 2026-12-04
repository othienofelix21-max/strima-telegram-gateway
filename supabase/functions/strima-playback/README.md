# Strima playback signing prototype

This is a **draft** of the server-side playback signer. It is not integrated into the current FlutterFlow player and has not been deployed to production.

The handler validates the caller's Supabase session, asks the existing movie or episode access function about the selected catalogue ID, and signs a matching gateway URL. For paid content, a URL expires no later than the active subscription. Only the configured HTTPS gateway host and a `/movie/<positive integer>` path can be signed. The signing key is supplied as a server-side environment variable and is never sent to the app.

Required runtime variables: `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `STRIMA_BUNNY_HOST`, and `STRIMA_BUNNY_SIGNING_KEY`. Do not put real keys in source control. Tests use dummy keys and mocked Supabase responses:

```sh
node --test supabase/functions/strima-playback/handler.test.mjs
```

Before any production cutover, the app must call this function and use its returned URL. A draft FlutterFlow custom action is included in `flutterflow/get_protected_playback_url.dart`; it has not been added to the live project or compiled. The player must handle a URL expiring during playback by requesting a fresh one and resuming. Android playback, subscriber access, free content, expired users, and failures need end-to-end tests.

The current `/download/<id>` route provides another way to access media, and downloads and administration share the current CDN endpoint. A production rollout needs a server-authorized download flow, appropriate quota handling, and CDN rules or separated endpoints that preserve administration and health checks. All alternate public endpoints and old links need to be secured as part of the same cutover. The existing FlutterFlow app and older installed versions currently use unsigned links; turning on token authentication on their live CDN without an app migration would interrupt playback and downloads.

Some catalogue entries use hosts other than the Telegram gateway and are intentionally rejected by this prototype. They need their own access-control strategy. A signed link can be shared until it expires and is not DRM.

The isolated Bunny test endpoint currently uses a test key that was displayed during testing. Rotate that key before using the endpoint for protected content. Do not use it as the production signing key.
