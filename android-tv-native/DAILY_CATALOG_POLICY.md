# Daily catalog and local availability policy

`PlaylistStore` reads the curated GitHub metadata feed at
`https://raw.githubusercontent.com/HYowshi/IPTV/main/app_channels.m3u`. Automatic
refresh becomes due 24 hours after the last complete cached download. A device
clock moving behind that time also makes it due. The activity decides when to
request a due update while online; this store does not run a background service.
Manual refresh may request an update sooner.

The app displays its saved catalog immediately. A successful download must parse
to a nonempty catalog and fit the size limit before an atomic cache replacement.
A failed, empty, oversized, redirected, or interrupted download leaves the last
complete cache available. Only catalog text is downloaded during refresh; channel
media is not scanned or probed.

The curated cache uses `remote-catalog-v2.m3u`. An older
`remote-catalog.m3u` remains an offline fallback, but its timestamp does not delay
the initial curated fetch. `lastSuccessfulUpdateMillis()` returns the curated
cache's successful write time, or `null` if no valid curated cache exists. A
valid imported playlist takes precedence over remote and bundled catalogs and
suppresses automatic refresh. Explicit refresh never overwrites an import.

`ChannelAvailabilityStore` records local playback observations independently of
playlist files. The activity reports success once playback produces a frame and
reports a failure only when it identifies an endpoint problem. Offline, cancelled,
and device/decoder failures must not be recorded as endpoint failures.

- A decisive endpoint error such as HTTP 404 or 410 hides that endpoint for 24 hours.
- Three transient endpoint failures within 24 hours hide it for six hours.
- Further callbacks during an active cooldown do not extend it.
- A playback success clears its cooldown and failure count.
- Cooldown expiry makes the endpoint visible for retry; another failed retry starts
  a new failure window.
- An updated stream URL or playback headers create an immediately eligible endpoint.
  Changes to a channel name, group, or identifier retain the endpoint observation.

Availability survives app restarts in an atomic, bounded state file containing
only endpoint fingerprints, counts, and times. Full URLs, URL query tokens, and
header values are not written there. Corrupt state makes channels eligible again;
it does not change any playlist. A device clock moving backwards also makes
future-dated observations ineligible to hide channels indefinitely.

All `PlaylistStore` and `ChannelAvailabilityStore` calls that access disk belong
on a worker thread. Visibility checks and local observations never access the
network.
