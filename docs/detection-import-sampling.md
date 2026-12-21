# Count imported records and choose a random detection sample

Open **Detections → New detection → From a CSV or JSON file** and choose a file.
The app reads it and displays three counts:

- Data records, excluding the CSV header and blank lines.
- Usable unique repositories, deduplicated case-insensitively.
- Duplicate or invalid records skipped.

Quoted multiline cells count as one record. CSV evidence cells can be up to
16 MiB, so existing detection exports with long fingerprints are accepted.

The slider initially selects all usable repositories. Drag it to a smaller
number, or enter an exact number, to choose a uniform random sample without
replacement. The page shows the selected count and percentage. Invalid sample
sizes block submission and are also rejected by the server.

**Import and continue** saves the selected repositories as a frozen source run.
The next page confirms the original counts and sample size, then offers the
existing detection methods, trace packs, agents, channels, and cost estimate.
Detection does not start during counting or importing. A blank sample size
(including submission without JavaScript) imports the complete usable list.

Only the selected repositories are eligible for that source run's detection.
The existing top-N setting can further narrow this already selected list. It does
not redraw the random sample. Resuming detection uses the frozen source rows.

The source run's `filter_spec.import` records the original counts, skipped count,
number sampled out, source-file SHA-256, selection method, and random seed. Source
rows retain their repository names and supplied metadata. The preview endpoint
does not create database records or contact GitHub.

## Preview API

`POST /api/detections/import/preview` accepts the same multipart `import_file` and
CSRF token as the import form. A valid response is:

```json
{"total_records": 5073, "usable_records": 5073, "skipped_records": 0}
```

`POST /detections/new` additionally accepts an optional integer `sample_size`
between 1 and the number of usable repositories. The server independently parses,
validates, samples, and freezes the submitted file. Counts from the browser are
never trusted to determine membership or bounds.
