import { createPlaybackHandler } from './handler.mjs';

Deno.serve(createPlaybackHandler(Deno.env.toObject()));
