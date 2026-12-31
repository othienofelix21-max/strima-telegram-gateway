# Channel imports

Mount the operator panel with a signed-in owner's existing Studio API client. Include import-panel.css on the host page. The panel creates text nodes for all external data and keeps unsaved edits in memory only.

```js
import {mountChannelImport} from './import-panel.mjs'
await mountChannelImport(container, {
  run: (p_action, p_data) => rpc('strima_library_import', {p_action,p_data}),
  verify: body => invokeAuthenticated('strima-verify-file',body)
})
```

Both callbacks must return the unwrapped JSON result, throw on HTTP errors, and refresh the current owner's session as needed. The verifier requires the same owner access as imports. Never place a server key or Telegram credentials in Studio.

After navigating away, remove the root element to stop scheduling subsequent verification requests. Confirm leaving when the user has unsaved changes. Selecting a channel or changing pages clears the current selection. Keep this module off viewer-facing pages.

Run `node import-panel.test.mjs` from this directory. Check in a private Studio preview before publication. The gateway image is a separate deployment.

