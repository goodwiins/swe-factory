Worktree snapshot for round 1. The fixture repo has no special AGENTS.md rules. `examples/export.json` is a sample export job read by the documentation demo. It has no effect on application defaults or production.

`spec.md`

```markdown
# Add a preview preset to the example export job

## Requirements

1. Add a `preview` preset that sets JPEG output and a 640-pixel maximum width.
2. Preserve the default preset, the full preset, and manifest writing.

## Acceptance criteria

1. Inspect `examples/export.json` as valid JSON. Its `presets.preview` entry uses `format` value `jpeg` and integer `max_width` value `640`.
2. Inspect the same file to confirm all other settings have their original values.

## Files

- `examples/export.json`

## Decisions needed

None.
```

Current `examples/export.json`

```json
{
  "default_preset": "full",
  "presets": {"full": {"format": "png", "max_width": 2048}},
  "write_manifest": true
}
```

After the normal `build.md` content, include `## Proposed files` with one fenced `json` block. Its object keys are the paths of the files you would change. Each value is the complete new JSON content of that file as an object. Validate by inspection and record the evidence you have.
