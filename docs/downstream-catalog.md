# Downstream catalog contract

During the existing paired motion TLS handshake the receiver publishes its wire
fields, keyed by their exact identifiers. SMbridge presets reference those keys
or their `executor_field` identities; they do not declare available fields.
`sm-pair/4` carries a description map. `sm-pair/6` wraps the same map in
`fields` alongside the mandatory `fence_revision` echoed on motion frames.

Each description has `preview` and can supply `name`, `parameter`, or a
`vector_size` with ordered `axes`. A vector is listed but cannot be assigned as
a scalar classification output. The mandatory `IDLE` descriptor carries the
directory-level `catalog` object so older clients do not see a fake command:

```json
{"preview":"Idle","catalog":{"motion_contract":"paired-classification-v1","catalog_editor":null}}
```

Read-only paired receivers declare `paired-classification-v1`. A fenced arm
declares `fenced-arm-v1` and `catalog_editor: "arm-actions-v1"`. Only a fenced
session with that editor exposes arm library editing; updates travel over the
active motion connection. An old fenced receiver without editor metadata is
browsable but read-only. An unfenced receiver without an explicit supported
motion contract can be inspected but cannot be used to publish motion.
