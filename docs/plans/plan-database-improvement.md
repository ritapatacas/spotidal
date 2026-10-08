# Database improvement plan

> Status: a design proposal, partly implemented since it was written — see
> `docs/agents/status.md` for what is still open.

## Objective

At the end of each playlist synchronization, ensure that:

- The playlist is registered in the database.
- Each track of the playlist is registered or updated in the database.
- The relationship between the playlist and each track is guaranteed, even when the track already existed.
- It is possible to query, for each playlist, the total number of tracks, how many have a FLAC file and how many have an MP3 file.
- It is possible to obtain the names of the playlist's tracks that have no local file at all.

This document describes only the plan. It includes no implementation.

## Current state

### Existing structure

The module `spotidal/model/library.py` already defines these tables:

- `tracks`: track metadata, including `spotify_id` and `tidal_id`.
- `files`: local files associated with a track, with `format`, `path` and `missing_at`.
- `playlists`: playlists identified by name, with Spotify and TIDAL IDs.
- `playlist_tracks`: many-to-many relationship between playlists and tracks, protected by a composite primary key.

The watcher and the reconciliation process already import `.flac` and `.mp3` files into `files`, and mark removed files with `missing_at`.

### Current gap

The sync flow in `spotidal/model/helpers/synchronizer.py` updates the playlist on TIDAL, but does not persist the Spotify-TIDAL mapping result into `MusicLibrary` at the end.

These cases also need to be handled separately:

- The track already exists in `tracks`, but does not yet exist in `playlist_tracks`.
- The track was found on Spotify, but was not found on TIDAL.
- The track is in the playlist, but has no local file yet.
- The file existed in the database, but is currently marked as missing.

## Model decisions

### Entity identity

1. Use the Spotify playlist ID as the primary external reference when available.
2. Use the Spotify and/or TIDAL track ID to locate an already known track.
3. Keep `track_id` as the stable internal identifier of the `tracks` table.
4. Use ISRC as an aid to reconciliation, without treating it as sufficient on its own when there is ambiguity.
5. Do not use the name alone to identify tracks, because versions, remixes or homonymous tracks may exist.

### Playlist uniqueness

Revisit the current uniqueness of `playlists.name`. Names are not a safe identity: two different playlists can have the same name. The plan should prioritize `spotify_playlist_id` and `tidal_playlist_id`, keeping the name only as an attribute shown to the user.

If old name-based data exists, prepare a migration that associates it with the external IDs before removing or changing that constraint.

### File state

For reports, consider a local file only a row in `files` whose `missing_at IS NULL` and whose file physically exists at the expected path.

The format must be normalized to values such as `flac` and `mp3`, regardless of case differences in the extension.

## Proposed sync flow

### 1. Obtain and normalize the data

After loading the Spotify playlist and completing the matching with TIDAL:

- Store the Spotify playlist ID and name.
- For each Spotify item, store the Spotify ID, title, artists, album, position and, when available, ISRC.
- Store the corresponding TIDAL ID when the matching succeeds.
- Preserve the items with no TIDAL match as playlist tracks, with an unresolved matching state.

The sync result must not be represented only by a list of TIDAL IDs, because that list loses the tracks whose matching failed.

### 2. Upsert the playlist

Add an upsert operation to the `MusicLibrary` layer that:

- Looks up the Spotify ID first.
- Updates the name, the TIDAL ID and `updated_at` when the playlist already exists.
- Creates a new playlist when it does not exist.
- Always returns the internal `playlist_id`.

The upsert must be idempotent: repeating the sync of the same playlist must not create duplicates.

### 3. Upsert the tracks

For each track in the normalized result:

- Locate the track by Spotify ID, TIDAL ID or ISRC, in this order of confidence.
- Create the row in `tracks` if it does not exist.
- Update metadata and external IDs without replacing valid values with `NULL`.
- Reuse the internal `track_id` when the track already exists.

Tracks with no TIDAL match must also be persisted with the available Spotify data. That way they can show up in the report of tracks without a local file and be reconciled in a future sync.

### 4. Guarantee the relationships

Insert a row in `playlist_tracks` for each track of the playlist using `INSERT OR IGNORE` or equivalent.

This operation must run for new tracks as well as for existing ones. The primary key `(playlist_id, track_id)` must prevent duplicates, but must not prevent repairing a missing relationship.

Explicitly decide whether the playlist order is needed. If it is, add a column such as `position` and handle order changes in the sync; if not, keep the relationship as a plain membership association.

### 5. Transaction and consistency

The playlist upsert, the track upserts and the creation of the relationships must happen in a single database transaction, per playlist.

Expected behavior on error:

- If the transaction fails, do not leave a partially persisted playlist.
- Log the error with enough context to repeat the operation.
- Do not automatically remove existing relationships or tracks without an explicit decision about removal behavior.

## Per-playlist report

Create a read operation in `MusicLibrary`, for example `get_playlist_inventory(playlist_id)` or equivalent, that returns a stable structure with:

```text
{
  playlist: { id, name, spotify_id, tidal_id },
  total_tracks: integer,
  tracks_with_flac: integer,
  tracks_with_mp3: integer,
  tracks_without_local_file: [
    { title, artists, spotify_id, tidal_id }
  ]
}
```

### Counting rules

- `total_tracks`: number of distinct tracks related to the playlist.
- `tracks_with_flac`: number of distinct tracks with at least one valid local FLAC.
- `tracks_with_mp3`: number of distinct tracks with at least one valid local MP3.
- `tracks_without_local_file`: tracks related to the playlist with no valid local FLAC or MP3.
- A single file, or several files of the same format, count only once per track.
- A track with both FLAC and MP3 counts in both format counts.
- Files with `missing_at` set do not count as local.

Counts must be computed with `COUNT(DISTINCT track_id)` and conditional aggregation, so that multiple locations or copies of the same file do not inflate the results.

### Local match criterion

The report must be based on the `files.track_id` association, not just on the file name. The title and artists must be returned to allow manual action, but must not be used as the only proof of a match.

## New feature: technical verification of MP3 files

### Objective

Add a technical verification of local MP3 files, independent of the track's association with a playlist. The verification must confirm that the file is readable, that it contains a valid MP3 stream, and that it meets the quality requirements defined for the library and for DJing.

FFmpeg/ffprobe will be the main tool, because it validates the stream content and does not rely only on extensions or ID3 tags.

### 1. File discovery

Reuse the locations registered in `locations` and the paths in the `files` table, instead of depending on a single fixed folder. The verification must:

- Select files with format `mp3` that are not marked as missing.
- Allow verifying a file, a location, a playlist or the entire library.
- Ignore temporary files such as `._*`.
- Confirm that the path still exists before starting `ffprobe`.
- Store the date and result of the last verification.

For a full verification, the operational equivalent should walk all MP3s and run `ffprobe` with structured output. The implementation must use `subprocess` with separate arguments, a timeout and JSON parsing (`-of json`), not fragile parsing of terminal text.

Manual diagnostic example:

```bash
find "/path/to/music" -type f -iname "*.mp3" -print0 |
while IFS= read -r -d '' file; do
    ffprobe -v error \
        -show_entries format=duration \
        -show_entries stream=codec_name,codec_type,bit_rate,sample_rate,channels \
        -of default=noprint_wrappers=1 \
        "$file" >/dev/null || echo "ERROR: $file"
done
```

In the application, replace the shell loop with a Python function that returns one result per file, including the technical error and the detected values.

### 2. Technical data to collect

For each MP3, collect and persist, when available:

- `codec_name` and `codec_type`.
- Average bitrate and per-frame bitrate, to distinguish CBR from VBR.
- Sample rate.
- Number of channels.
- Duration.
- Number of frames and any read/decoding errors.
- ID3 tag state.
- Presence of artwork, as information only, not as an audio quality criterion.
- Verification date, `ffprobe` version and error message.

Evaluate whether these fields belong directly in `files` or in a table of their own, for example `file_validation_results`. A separate table is preferable if a verification history must be kept; fields in `files` are enough if only the latest result is needed.

### 3. Readability and integrity checks

Run two complementary checks:

1. `ffprobe` to validate the container, streams and technical metadata.
2. A full decoding test with FFmpeg, for example sending the audio to `null` with `-v error` and `-xerror`, to detect unreadable frames that a superficial read might not reveal.

A file must be marked technically invalid when:

- The process fails, exceeds the timeout or produces no audio stream.
- The codec is not `mp3`.
- There are parsing or decoding errors.
- The duration is missing, not finite, or less than or equal to zero.

The result must distinguish `probe_error`, `decode_error`, `invalid_stream`, `valid` and any other necessary states, instead of storing just a boolean.

### 4. Quality rules for DJing

Separate technical validity from conformity with the quality profile. An MP3 can be playable and technically valid without meeting the chosen profile.

Suggested initial profile, configurable:

- Codec: `mp3`.
- Bitrate: 320 kbps CBR as the target.
- Sample rate: 44.1 kHz.
- Channels: stereo, i.e. 2 channels.
- Duration: greater than zero.
- Frames: no parsing or decoding errors.
- VBR: detected and reported separately from CBR.
- Joint Stereo: accepted as valid, not marked as a defect.
- ID3 tags: validated separately; invalid tags must raise a warning, not automatically invalidate the audio.
- Artwork: optional and must never affect the audio quality classification.

Return at least two classifications:

- `technical_status`: whether the file is readable and contains valid MP3 audio.
- `quality_status`: whether it meets the configured profile.

Examples of non-conformity reasons: `not_320kbps`, `vbr`, `unexpected_sample_rate`, `not_stereo`, `zero_duration`, `decode_error` or `invalid_id3`.

### 5. Persistence in the database

Add a migration to store the latest result per file, or a history, depending on the Phase 1 decision. The model must allow:

- Quickly querying technically valid MP3s.
- Distinguishing invalid files from files not yet verified.
- Repeating the analysis after a change to the file.
- Invalidating or repeating the analysis when `file_size`, path or modification date change.
- Storing the error without losing valid metadata collected previously.

Use a transaction to persist the result of each file. Do not remove the file record or its relationship with the track when validation fails.

### 6. Integration with the playlist inventory

Decide whether the existing counts should consider:

- Any local MP3.
- Only technically valid MP3s.
- Only MP3s that also meet the quality profile.

Recommendation: keep distinct counts in the report, for example `tracks_with_mp3`, `tracks_with_valid_mp3` and `tracks_with_quality_mp3`, so as not to hide the difference between presence, readability and conformity.

A track with several MP3s must still count once per category. If a track has one invalid MP3 and one valid MP3, it counts as having a valid MP3, but the report must be able to list the invalid file separately.

### 7. Interface and execution

Add an explicit verification operation, not run automatically on every sync by default. The interface must allow:

- Verifying the entire library.
- Verifying only outdated or never-verified files.
- Verifying the MP3s of a playlist.
- Showing progress, total files, valid, invalid and non-conforming.
- Looking up the path and the reason for each problem.

The process must limit concurrency so as not to saturate CPU and disk, and must carry on with the remaining files when an individual file fails.

### 8. Acceptance tests for the feature

- A valid MP3 at 320 kbps CBR, 44.1 kHz and stereo is classified as technically valid and conforming.
- A VBR MP3 is detected and kept apart from CBR.
- Joint Stereo is not flagged as an error.
- A file with a `.mp3` extension but a different codec is rejected as an MP3 stream.
- A corrupted file, or one with unreadable frames, is detected by `ffprobe` or by the decoding test.
- A zero or missing duration is reported as invalid.
- A sample rate other than 44.1 kHz or a bitrate other than 320 kbps produces non-conformity, without necessarily indicating an unreadable file.
- Invalid ID3 tags produce the defined state/reason, without confusing a tag error with an audio error.
- Missing artwork affects neither validity nor audio quality.
- A failure on one file does not interrupt the library verification.
- Repeating the verification without changes does not create duplicate results.
- Changing the file forces a new verification.
- The playlist inventory distinguishes MP3 presence, technical validity and quality conformity.

## Migration and integrity

1. Take an inventory of the existing database before the change.
2. Create a versioned migration for any schema change.
3. Add indexes for queries by `spotify_playlist_id` and `tidal_playlist_id`, and for the combination used in the relationships.
4. Evaluate uniqueness constraints for external IDs on the `playlists` and `tracks` tables.
5. Run a reconciliation routine to detect invalid relationships or duplicate tracks before enabling the new flow.
6. Make sure foreign keys remain enabled on all connections.
7. Define a policy for playlists and tracks removed at the source: keep history, remove relationships, or mark as inactive. Do not delete data silently.

## Execution phases

### Phase 1: Contract and diagnosis

- Confirm whether the playlist must store track order and duplicates.
- Confirm which directories and locations count as local.
- Document examples of current data and ambiguous matching cases.
- Define the report's return contract.

### Phase 2: Persistence layer

- Implement the transactional upsert operations.
- Implement the playlist-track relationship guarantee.
- Review constraints, indexes and migrations.
- Create unit tests for insertion, repetition and repair of relationships.

### Phase 3: Sync integration

- Build a normalized result that includes both successful matches and failures.
- Persist the data at the end of the sync, after the matching and before finishing the operation.
- Make sure the same behavior is used by the CLI-initiated sync and by the download flow.
- Test partial failures and repeating the sync.

### Phase 4: Local inventory

- Implement the per-playlist counts query.
- Implement the query/list of tracks without a local file.
- Validate the report after importing, converting, moving and removing files.
- Decide whether the report is exposed first through the CLI, an API, or both.

### Phase 5: Reconciliation and maintenance

- Run the directory reconciliation before generating reports.
- Monitor inconsistencies between files, tracks and relationships.
- Add logs and metrics for unmatched tracks and tracks without a file.
- Update the documentation and the README when the feature is implemented.

## Acceptance tests

- Sync a new playlist and verify one row in `playlists`.
- Verify one row in `tracks` for each Spotify item, including items with no TIDAL match.
- Repeat the sync and confirm there are no duplicate playlists, tracks or relationships.
- Manually remove a relationship and repeat the sync; confirm the relationship is recreated.
- Associate a FLAC and an MP3 with the same track; confirm both counts go up by one.
- Associate several copies of the same track; confirm the counts use distinct tracks.
- Remove a file and reconcile the location; confirm it stops counting.
- Confirm the list of tracks without a file has the correct title and artists.
- Confirm an empty playlist has zero counts and a defined behavior.
- Confirm that two playlists with the same name but different IDs do not share the same entity.

## Expected outcome

After this plan is implemented, the database will be the source of truth for the relationship between playlists, tracks and local files. The sync will also store incomplete information, instead of losing tracks with no match, and it will be possible to answer deterministically:

- How many tracks each playlist has.
- How many of those tracks have a FLAC.
- How many have an MP3.
- Which ones have no local file at all.
