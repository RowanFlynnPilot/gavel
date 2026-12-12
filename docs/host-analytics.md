# Counting what readers do in the tracker, in the newsroom's own analytics

The tracker is shown in a frame on the newsroom's page. That page's
analytics (Google Analytics, for WP&R) counts visits to the page but cannot
see inside the frame. With `analytics.host_origin` set in `instance.json`,
the tracker hands each reader action to the page it is framed in, and the
script below, on that page, passes it to the analytics already running
there.

Nothing is loaded and no cookie is set inside the frame. The tracker sends
the name of the action and a few labels (which board, which kind of link,
how many days before the meeting). It never sends anything a reader typed
or anything about who they are.

## The script

Paste this once on the page that holds the tracker, in a Custom HTML block
next to the embed. Change `TRACKER` if the tracker is served from another
address: it is the address in the frame's `src`, up to and not including
the first single slash.

```html
<script>
(function () {
  var TRACKER = "https://rowanflynnpilot.github.io";
  window.addEventListener("message", function (e) {
    var d = e.data;
    if (e.origin !== TRACKER || !d || d.type !== "gavel-event" || typeof d.event !== "string") return;
    var name = d.event.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 24);
    if (!name) return;
    var raw = (d.props && typeof d.props === "object") ? d.props : {}, params = {};
    Object.keys(raw).slice(0, 8).forEach(function (k) {
      var key = k.replace(/[^a-z0-9_]/gi, "").slice(0, 40), v = raw[k];
      if (!key) return;
      if (typeof v === "number" && isFinite(v)) params[key] = v;
      else if (typeof v === "string" && v) params[key] = v.slice(0, 100);
    });
    window.dataLayer = window.dataLayer || [];
    (window.gtag || function () { window.dataLayer.push(arguments); })("event", "meeting_tracker_" + name, params);
  });
})();
</script>
```

It listens only to the tracker's address, ignores anything that is not one
of the tracker's events, and cuts every name and label to a fixed length.

## What shows up in Google Analytics

Under Reports, Engagement, Events, within a day (Realtime shows them at
once):

| Event | When | Labels |
|---|---|---|
| `meeting_tracker_agenda_preview` | a reader opens an upcoming meeting's agenda preview | `source` (board), `days_before` |
| `meeting_tracker_chance_to_speak` | a click in "Your chance to speak" | `source`, `kind` (hearing, comment, pointer), `days_before` |
| `meeting_tracker_meeting_opened` | a reader opens a meeting's summary | `source`, `committee` |
| `meeting_tracker_correction_link` | a click on "Request a correction" | `source` |
| `meeting_tracker_outbound_link` | a click out to a recording, agenda, calendar | `source`, `kind` |
| `meeting_tracker_filter` | a board or topic filter | `source`, `panel` |
| `meeting_tracker_archive` | browsing or searching older meetings | `action`, `source` or `issue` |
| `meeting_tracker_bookmark` | a meeting saved | |

Event counts need no setup. To break a count down by a label (agenda
previews by board, or by days before the meeting), register the label once
in Google Analytics: Admin, Custom definitions, Create custom dimension,
scope Event, with the label's name (`source`, `kind`, `days_before`,
`committee`) as the event parameter.

## What is not counted

- The editor's preview (`/preview/`) reports nothing.
- A reader who opens the tracker at its own address, outside the newsroom's
  page, is not counted: there is no page around it to hand events to.
- Nothing from before the day the script went onto the page.
