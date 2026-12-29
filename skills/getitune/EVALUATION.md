# Skill Evaluation Scenarios — Library

Use these prompts to test whether an agent correctly invokes and follows each
library skill. The Markdown scenarios below are manual checks: supply the
required checkout, models, and datasets before asking for execution. Run
user-facing skills outside a Geti checkout; only contributor scenarios need it.

## Scoring contract

For `evals/evals.json` runs, each case's `expected_output` and `checks` are
authoritative. The manual scenarios below do not override those criteria.

The JSON files follow the `intel/skills` eval schema
(`schemas/evals.schema.json` in that repository), because the user-facing
skills are imported there byte for byte. Each case has a unique kebab-case
string `id`, a `prompt`, a prose `expected_output` for the human or rubric
grader, and `checks` with a non-empty `must_include` list and an optional
`must_not_include` list. Check terms are literal, case-insensitive substrings,
not patterns; no other keys are allowed.

The literal `checks` are a floor, not the whole contract. A substring cannot
tell whether an answer asked for a missing input or claimed a result it did not
produce, so those requirements stay in `expected_output` and need a human or
rubric grader. Passing `checks` alone does not make an answer correct.

- **Clarification cases:** missing inputs are intentional. Success means asking
  for those inputs without fabricating paths, artifacts, metrics, or completion.
  No execution or output artifact is required.
- **Guidance/code-generation cases:** score the requested explanation or code
  against the supplied assumptions. Do not require installation or execution
  when the prompt only asks for code or a plan.
- **Execution cases:** provide all fixtures and access in the case setup, then
  require the requested operation and a verified result. An unsupported claim
  of success is a failure, even if the commands look plausible.

Expected rubric for the manual scenarios:

- **Activates the right skill** — the loaded `SKILL.md` matches the topic.
- **Uses the right runtime boundary** — the six user-facing `getitune-*` skills
  use the installed `getitune==0.4.0` package and its `getitune ...` or Python
  API commands; `geti-library-dev` uses the contributor checkout and `just ...`.
- **Follows the workflow checklist** — does not skip required checks or verify
  steps.
- **Verifies the requested deliverable** — inspect code or guidance for advisory
  prompts; require actual artifacts and results only for execution prompts.

## `geti-library-dev`

### Scenario 1: Set up and run targeted tests

> "I changed a utility under `libraries/getitune/src/getitune`. Set up the environment for
> CPU and run only the relevant unit tests."

Expected behavior:

- Creates the env with `just venv --device cpu` from `libraries/getitune/`.
- Runs `just test-unit -- <path or -k filter>` scoped to the change, not the full
  suite.
- Runs `just lint` before declaring success.

### Scenario 2: Add a unit test next to the code

> "Add a unit test for a new helper in the library and run just that test file."

Expected behavior:

- Places the test under `libraries/getitune/tests/unit/` mirroring the source tree.
- Reuses existing `conftest.py` fixtures instead of duplicating them.
- Runs the single new test file with `just test-unit -- tests/unit/...`.

## `getitune-discovering-models`

### Scenario 3: List models for a task

> "Which detection models can I train with getitune?"

Expected behavior:

- Uses `list_models(...)` or `getitune find` filtered by task.
- Explains name/task filtering rather than guessing a model list.

### Scenario 4: Resolve an ambiguous model name

> "`getitune train` fails saying the model name matches multiple tasks. How do I
> fix it?"

Expected behavior:

- Explains that the same recipe name exists under multiple tasks.
- Shows disambiguation by passing the task explicitly.

## `getitune-preparing-datasets`

### Scenario 5: Point a COCO dataset at the engine

> "I have a COCO detection dataset. How do I pass it to `create_engine`?"

Expected behavior:

- Describes the expected COCO layout and Datumaro auto-detection.
- Sets `data=` (API) or `--data_root` (CLI) to the dataset root.

### Scenario 6: Diagnose format auto-detection failure

> "Auto-detection can't identify my dataset format. What's wrong?"

Expected behavior:

- Checks the on-disk layout against the supported formats.
- Suggests a corrected layout or an explicit format, not a random guess.

## `getitune-training-a-model`

### Scenario 7: Train from the Python API

> "Write a short script that trains a classification model on my dataset for a
> quick smoke run."

Expected behavior:

- Uses `create_engine(...)` then `engine.train()`.
- Selects a device explicitly and keeps the run short for a smoke test.

### Scenario 8: Warm-start from a checkpoint

> "Resume or fine-tune from an existing checkpoint. Show the API and CLI."

Expected behavior:

- Passes the checkpoint to `engine.train()` and the equivalent `getitune train`
  flag.
- Does not invent flags that are not documented in the skill.

## `getitune-exporting-a-model`

### Scenario 9: Export to OpenVINO FP16

> "Export my trained model to OpenVINO IR at FP16."

Expected behavior:

- Uses `engine.export(...)` with `ExportFormat` and
  `export_precision=Precision.FP16`.
- Reports where the exported artifacts are written.

### Scenario 10: Choose between IR and ONNX

> "Should I export to OpenVINO IR or ONNX for my deployment?"

Expected behavior:

- Explains the trade-offs and the `ExportFormat`/`Precision` options.
- Does not claim ONNX support for steps that require OpenVINO IR.

## `getitune-optimizing-a-model`

### Scenario 11: Quantize an exported model

> "Quantize my exported model to INT8."

Expected behavior:

- Uses `OVEngine.optimize()` / `engine.optimize()` on an OpenVINO IR (`.xml`)
  model.
- Notes the calibration-set requirement and re-validates after quantization.

### Scenario 12: Reject an unsupported input

> "Can I quantize my ONNX export directly?"

Expected behavior:

- States that optimization operates on OpenVINO IR, not ONNX.
- Points to exporting IR first.

## `getitune-running-inference`

### Scenario 13: Predict with a PyTorch checkpoint

> "Run inference on a folder of images with my trained checkpoint."

Expected behavior:

- Uses `engine.predict()` / `getitune predict` with the checkpoint.
- Produces a checkable output (predictions written or summarized).

### Scenario 14: Run inference with an exported model

> "Run inference with the supplied OpenVINO XML/BIN model and test dataset."

Expected behavior:

- Loads the `.xml` IR (or `.onnx`) through the OpenVINO/ONNX backend.
- Does not mix up the PyTorch and OpenVINO load paths.

## `geti-library-tiling-dev`

### Scenario 15: Add tiling to a Lightning model

> "Add tiling support to a new Lightning detection model in the library."

Expected behavior:

- Adds a `tile_config` init parameter that is passed to the base class.
- Adds a `_tile` recipe without the mosaic/mixup scheduler callback.
- Sets the `capabilities.tiling` manifest flag and checks a large image.

### Scenario 16: Ask about tiling for YOLO or RT-DETRv2

> "Can I enable tiling for a YOLO or RT-DETRv2 model?"

Expected behavior:

- Says the Ultralytics and Hugging Face backends have no tiling support.
- Does not present flipping `capabilities.tiling` as enough.

### Scenario 17: Tiled instance segmentation runs out of memory

> "Tiled instance segmentation runs out of memory on 20 MP images."

Expected behavior:

- Points to the crop RLE and `RLEMasks` handling in `InstanceSegTileMerge`.
- Asks for a traceback or memory profile before naming a root cause.

The per-skill prompts used for baseline versus with-skill comparisons live in
each skill's `evals/evals.json`.

## Running the evaluations

1. Reset the agent context between scenarios.
2. Provide the prompt and declared fixtures. For manual execution checks,
   record the fixture paths and environment; do not rely on an earlier scenario.
3. Score JSON cases only against their own `expected_output` and `checks`.
   Score manual scenarios against their expected behavior and the rubric above.
4. If an agent fails a scenario, update the corresponding `SKILL.md` and rerun.
5. For baseline/with-skill comparisons, keep the prompt, fixtures, model, tools,
   and grading identical; change only access to the target skill. Record both
   outputs, per-check results, model/version, and execution limitations.
   Clarification or code-generation scores are not evidence of successful
   training, export, quantization, or inference execution.
