# Hugging Face Hub dataset export

- Scope: `libraries/getidata/` (upload sink), `application/backend/` (export job + API), `application/ui/` (export dialog).
- Supersedes: nothing.
- Related docs: [Dataset import & export](dataset-ie.md), [Datasets](dataset.md), [Jobs](jobs.md), [API](api.md).
- Status: proposed design; this document does not enable the feature. The design is informed by a working
  reference implementation, so the schemas, validators, and flow described below are validated shapes rather than
  guesses; the implementation will be offered as a follow-up PR once this document is agreed.
- Issue: #6603. Structure reference: the Roboflow Universe import design (#7979).

---

## 1. Context

Geti users should be able to push a project's dataset to a [Hugging Face Hub](https://huggingface.co) dataset
repository directly from the export dialog, without the manual "download zip, upload to the Hub" round trip.
The Hub is a natural destination for sharing and versioning datasets, but today the only supported path is an
intermediate archive download.

Hugging Face is an upload *destination*, not a disk format. A Hub dataset repository is a plain git repository
with conventions for metadata (the README dataset card); nothing forces a particular on-disk layout. The design
therefore reuses the existing export pipeline and swaps the destination: instead of writing a zip archive to the
staging area, the job uploads the dataset to the Hub.

### Current code and constraints

- [Dataset export](../backend/app/execution/dataset_export/export.py) is a single job type
  (`export_dataset`) that loads a project's dataset as a getidata `Dataset`, applies optional filtering
  (labels, subsets, unannotated items), and writes the result to the staging area in the requested
  [`DatasetFormat`](../backend/app/models/dataset.py).
- `VALID_FORMATS_PER_TASK` in [the export job params](../backend/app/models/jobs/export_dataset_job.py)
  restricts the offered formats per task type; lossy formats (COCO, YOLO, VOC) cannot represent videos, empty
  labels, or subset information, which the UI surfaces as warnings.
- getidata already has a lossless native layout (`data.parquet` + `metadata.json` + media files) produced by its
  `export_dataset()`: it round-trips back into Geti and is loadable by any Parquet reader.
- The backend already talks to the Hub: `huggingface-hub` is a direct backend dependency (model base-weights
  integration), and Geti's established secrets pattern (MQTT, IP-camera credentials) is to read credentials from
  the server environment at use time rather than store them in the database.

---

## 2. Supported tasks and dataset formats

The upload carries the **native getidata layout** — the same lossless layout used by the Geti export format —
so it is offered for every task type that supports export, with no format-specific restrictions:

| Task type                                | Offered | Notes                                                                       |
| ---------------------------------------- | ------- | --------------------------------------------------------------------------- |
| Classification (single- and multi-label) | Yes     | No single-label constraint, unlike the YOLO classification folder format.   |
| Detection                                | Yes     | Boxes and labels preserved as-is in the Parquet table.                      |
| Instance segmentation                    | Yes     | Polygon geometry preserved as-is in the Parquet table.                      |

Because the payload is the lossless native layout, the format warnings shown for COCO/YOLO/VOC (videos, empty
labels, subset information) do not apply; the UI suppresses them for the Hugging Face option, as it already
does for the Geti format.

### What the repository contains

```text
<repo_id>/
├── README.md        # generated dataset card (see section 3)
├── data.parquet     # the dataset table; media paths are relative to the repository root
├── metadata.json    # schema and category (label) definitions
├── images/          # exported media files
└── videos/          # when the dataset contains videos
```

### Hugging Face conventions and limitations

The Hub does not force a file layout on dataset repositories: any files are accepted, and metadata travels in the
README dataset card. Two conventions are relevant:

- **Dataset card.** A `README.md` with YAML front matter is the Hub's metadata convention (license, dataset
  info, tags). The upload generates this card automatically; see section 3.
- **Dataset viewer.** The Hub's online viewer only renders repositories that follow the data-file conventions
  recognized by the `datasets` library (e.g. `ImageFolder`, or split-named Parquet files with image/label
  columns). The native getidata layout is deliberately not one of these, so v1 repositories will not get
  rendered image/annotation previews on the Hub. The data itself is fully usable: any Parquet reader can load
  the table directly (including over `hf://` URIs), and the repository round-trips losslessly back into Geti
  via `snapshot_download` + the existing dataset import.

Whether to also produce a `datasets`-native layout (which would gain the viewer at the cost of the heavy
`datasets` dependency and a lossy schema projection for boxes/polygons) is captured as an open question
(section 9, item 6).

### Limitations vs the currently supported Geti export formats

There are no lossy-format limitations — the payload is the native layout. The differences are in the destination:

- No archive is written to the Geti staging area; the only output is the Hub repository. Users who want a local
  zip continue to use the existing formats.
- The upload requires outbound network access from the Geti server to the Hub (or a Hub-compatible endpoint),
  which the zip formats do not.
- Re-import into Geti uses the Hub download + existing import path rather than a single staging upload.

---

## 3. License and metadata

Each upload generates a **README dataset card** from the dataset itself: YAML front matter with the split sizes
(per-subset `num_examples`, total), a `geti` tag, and a body documenting the repository layout, the label names,
the feature schema, and how to load or re-import the data. The card is regenerated on every export, so it always
matches the uploaded data.

**License is deliberately not set.** Geti cannot know under which terms a user may distribute their data, so the
card ships without a `license` key and the user sets it on the Hub, where it is a first-class editable field.
The sink accepts an optional `license` parameter, but v1 does not expose it in the API or UI. Whether to expose
it (and where) is an open question (section 9, item 5).

**Subset names** in the card's split info use Geti's terms (`TRAINING` / `VALIDATION` / `TESTING`) and the
Parquet table keeps the subset field as-is. The Hub's own conventions (`train` / `validation` / `test`) are not
applied; this is an open question (section 9, item 7).

---

## 4. Proposed API changes

The change is additive and reuses the existing `export_dataset` job end to end.

### 4.1 Backend models

- `DatasetFormat` gains a `HUGGINGFACE = "huggingface"` member, and `VALID_FORMATS_PER_TASK` lists it for all
  three task types. The enum drives the UI radio list, request validation, and execution dispatch, the same way
  the YOLO format's task-specific handling already works.
- A new destination model rides along in the job params:

```python
class HFDatasetExportDestination(BaseModel):
    repo_id: str = Field(min_length=1, description="Hub repository ID in 'namespace/name' or bare 'name' form")
    private: bool = Field(True, description="Whether the created repository is private")
    create_repo: bool = Field(True, description="Whether to create the repository when it does not exist")
```

- `ExportDatasetJobParams` gains `hf_destination: HFDatasetExportDestination | None = None`, validated with the
  existing `model_validator` style: the destination is **required iff** `export_format` is `huggingface` —
  a Hugging Face export without a destination, or a destination attached to another format, is rejected.

The token is deliberately not part of this model (see section 5).

### 4.2 API request

The export request gains an optional `hf_destination` field in its parameters; the router maps it onto the job
params model and the request is rejected with HTTP 400 when the combination is invalid.

```json
{
  "job_type": "export_dataset",
  "project_id": "103b9b76-ada6-4381-91bf-fa315fe5cb66",
  "parameters": {
    "export_format": "huggingface",
    "filters": { "labels": ["person", "car"] },
    "hf_destination": {
      "repo_id": "my-user/my-dataset",
      "private": true,
      "create_repo": true
    }
  }
}
```

`repo_id` is a Hub repository ID: `namespace/name`, or a bare name that the Hub resolves against the token
owner's namespace. Visibility and creation default to `private: true` and `create_repo: true`. Submission
returns the existing `202` job response; the job is polled and cancelled through the existing job endpoints.

### 4.3 Execution flow

```mermaid
sequenceDiagram
    actor User
    participant UI as Geti client
    participant API as Jobs API
    participant Job as export_dataset job
    participant Sink as getidata upload sink
    participant Hub as Hugging Face Hub
    User->>UI: Select Hugging Face, enter repo id + visibility
    UI->>API: POST /api/jobs (export_dataset + hf_destination)
    API-->>UI: 202 JobView
    API->>Job: Existing export job with destination params
    Job->>Job: Load dataset, apply filters (existing prepare step)
    Job->>Sink: upload_dataset_to_huggingface(dataset, repo_id, ...)
    Sink->>Sink: export_dataset() to temp dir + generate README card
    Sink->>Hub: create_repo (repo_type="dataset", unless disabled) + upload_folder (repo_type="dataset")
    Sink-->>Job: repository URL
    Job-->>UI: DONE, pinned message with the repository URL
```

Inside the job, the existing load/filter/empty-check steps run unchanged. When the format is `huggingface`, a
single new step replaces the staging-area write: it calls the getidata sink (below), which exports the dataset
with the existing native exporter into a temporary directory, generates the dataset card, creates the dataset
repository if needed (`repo_type="dataset"`, `exist_ok=True`), uploads the folder to it, and returns the
repository URL. The job pins the URL returned by the sink in its final message (on the public Hub,
`https://huggingface.co/datasets/<repo_id>`, derived from the endpoint the sink used rather than interpolated
from the request); nothing is written to the staging area. An empty-after-filters dataset short-circuits
exactly as it does today, without contacting the Hub.

`create_repo` runs before the transfer, so a failed or cancelled upload can leave an empty (private) repository
behind. Re-running the export is safe: creation is idempotent, and the upload passes `delete_patterns` so the
repository ends up an exact mirror of the latest export — `upload_folder` on its own only adds and updates
files, which would leave stale media behind after a re-export that contains fewer samples. The consequence of
the mirror semantics: files a user added to the repository by hand are also removed by the next export; the
repository is treated as export-owned.

### 4.4 getidata upload sink

A new `getidata.huggingface` module provides the sink; getidata's on-disk `DataFormat` registry is untouched
(Hugging Face is not a detectable disk format). Conceptual signature:

```python
upload_dataset_to_huggingface(
    dataset, repo_id, *, token=None, endpoint=None,
    private=True, create_repo=True, revision="main", license=None,
) -> str  # returns the repository URL
```

`repo_id` is validated against the Hub's identifier rules (letters, digits, `_`, `-`, `.`; at most one `/`
separator; no leading punctuation) **before** any Hub call. `token` and `endpoint` default to `None`, which
lets `huggingface_hub` resolve the token (see section 5) and the public Hub endpoint; pointing `endpoint` at a
Hub-compatible enterprise deployment is supported. Both Hub calls pass `repo_type="dataset"` explicitly —
`HfApi` otherwise defaults to model repositories, and the dataset type is what produces the `datasets/`
repository URL and Hub behavior.

### 4.5 Rejected alternatives

| Alternative                                            | Why rejected                                                                                                      |
| ------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------- |
| A separate `upload_dataset_to_huggingface` job type    | Duplicates the load/filter/validate half of `ExportDataset` and forks the UI dialog for no user-visible benefit.  |
| A getidata `DataFormat` member for Hugging Face        | Format detection could never detect it on disk; it is a transport target, so it belongs in the backend enum only. |
| Uploading a COCO/YOLO zip to the repository            | No Hub viewer benefit, not directly loadable, and loses Geti-specific metadata (videos, subsets, empty labels).   |
| Building the upload on the `datasets` library          | Heavy dependency and needs a lossy schema projection for boxes/polygons; kept as an open question instead.        |

---

## 5. Authentication

The Hub access token is **not** an API parameter and is never stored by Geti. The backend passes `token=None`
and `huggingface_hub` resolves the credential itself: the `HF_TOKEN` environment variable, or the local
`hf auth` cache of the server user. This follows Geti's established secrets pattern (MQTT and IP-camera
credentials are likewise read from the environment at use time, never persisted) and the precedent of the
model base-weights Hub integration. Concretely: the token appears in no request schema, no job params model,
no database record, and no log line — job records are persisted, so anything that rides in job params must be
treated as stored data.

The UI states this in the dialog ("The upload uses the Hugging Face access token configured on the server") so
users are not surprised by which Hub identity owns the upload.

**Consequence:** one deployment = one shared Hub identity. All uploads run as the token owner, and any user
who can start an export can direct project data to any namespace that token can write to by naming it in
`repo_id` — a tenant-isolation consideration, not only an identity-display one. A per-user token model (each
user supplies their own token per export, like the Roboflow import's per-request API key) would fix both the
identity and the isolation problem but requires deciding where per-user credentials live — Geti currently has
no per-user secrets store. Both options are laid out as an open question (section 9, item 4).

---

## 6. Proposed UX flow

The feature lives entirely inside the existing export dialog; there is no new screen or job-list surface.

```text
Export dataset
Format        ( ) Geti    ( ) COCO    ( ) YOLO    (•) Hugging Face

Hugging Face repository ID
              [ namespace/dataset-name                          ]
Visibility    (•) Private (recommended)    ( ) Public

              The dataset is uploaded as a Hugging Face dataset repository.
              The upload uses the Hugging Face access token configured on the server.

                              [Cancel] [Export]
```

Behavior:

- The **Hugging Face** option is offered for all task types that support export, including multi-label
  classification (no single-label constraint in this path). Selecting it reveals a repository-ID text field
  (placeholder `namespace/dataset-name`, required) and a visibility radio group defaulting to
  **Private (recommended)**.
- The lossy-format warnings (videos / empty labels / subsets) are suppressed for this option, since the upload
  carries the lossless native layout — the same treatment as the Geti format.
- Submitting sends the normal export request plus `hf_destination`; the server-side defaults fill
  `create_repo`. The job then appears in the existing jobs list like any export; on success its pinned message
  shows the repository URL. There is no download action, since no staging artifact is produced.
- English strings ship first (`dataset.export.huggingFace.*`); the remaining locales follow the project's
  existing translation practice.
- No client-side repository-ID prevalidation in v1 — the server-side pattern check plus the Hub's own error
  are the validation surface (see section 9, item 2).

---

## 7. New dependencies

- **getidata:** `huggingface_hub` becomes an optional extra — `getidata[huggingface]`, constraint
  `~=1.29` (resolved to `1.33.0` in the lockfile). The import is lazy, inside the upload call, with an
  actionable `ImportError` pointing at the extra, mirroring the existing `hf_hub_helper` pattern. Existing
  getidata consumers that never call the sink see no new dependency.
- **Backend:** no new dependency. `huggingface-hub~=1.29.0` is already a direct backend dependency (model
  base-weights), so the lazy import resolves in the backend environment without any `pyproject.toml` change;
  the backend lockfile only records the new getidata extra.
- **Not added:** the `datasets` library (deliberately out of v1 — see section 9, item 6). The upload goes through
  `HfApi.upload_folder`, which handles large files (LFS/xet) natively; `hf-xet`, `httpx`, and `tqdm` arrive
  transitively with `huggingface_hub` and are recorded in the lockfile.

---

## 8. Testing

The reference implementation is fully mocked: a fake `huggingface_hub` module is injected into `sys.modules`
in tests (the same pattern the backend uses for its Hub helpers), so **no test performs network access or
needs a real token**.

| Layer             | Coverage                                                                                                                                                                                                                                                                                            |
| ----------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| getidata sink     | Repo-ID pattern accept/reject; card front matter (splits, tags, license handling); lazy-import error; invalid repo id rejected before any Hub call; native layout + card + media present in the uploaded folder; `create_repo=False` skips creation; custom endpoint forwarded; returned URL shape. |
| Backend models    | `huggingface` valid for all three task types; destination required for `huggingface` and rejected for other formats; defaults (private, create); non-empty repo id.                                                                                                                                 |
| Backend API       | `202` with the destination forwarded into job params; missing destination rejected with `400` and no job submitted.                                                                                                                                                                                 |
| Backend execution | Upload step calls the sink with the destination and pins the URL; missing-destination guard; `execute()` branches to the upload and skips the staging-area export.                                                                                                                                  |
| UI                | Option visible for every task type; destination fields appear on selection with private preselected; no lossy-format warnings; request body carries `hf_destination`; token note visible.                                                                                                           |
| i18n              | The locale/translation suites keep the new English keys consistent (no unused/duplicated keys, full coverage).                                                                                                                                                                                      |

Suite results for the reference implementation: getidata **814 passed** (20 new), backend **1824 passed**
(12 new), the export-dialog suite **17 passed** (3 new), and the i18n suites **54 passed** — all green, zero
network.

A **live end-to-end check** remains a follow-up: an opt-in test (not part of CI) that uploads a tiny dataset to
a throwaway Hub repository using a single-purpose token, verifies the rendered card and repository content,
exercises the failure paths (bad token, missing repo with `create_repo=False`), and deletes the repository.

---

## 9. Open questions

These are the points where maintainer input is wanted; each carries the current proposal so the answers only
need to confirm or redirect.

1. **Create vs require-existing repository.** v1 proposes `create_repo=True` (private). Should Geti instead
   require the repository to already exist, to never create repos on a user's account on their behalf?
2. **Repository-ID UX and prevalidation.** A single free-text `namespace/name` field, or a separate namespace
   picker? Should submission validate the namespace against `whoami` (adds a Hub round trip to the request
   path) or is failing inside the job with the Hub's own error acceptable?
3. **Visibility default.** Proposal: private. Publishing possibly sensitive data should never be the default;
   the UI marks private as recommended.
4. **Token model: shared server identity vs per-user tokens.** The server-side token keeps credentials out of
   the database and job records entirely, at the cost of one shared Hub identity per deployment (all uploads
   are owned by the token owner). Per-request user tokens (as the Roboflow import does for its API key) would
   attribute uploads correctly but need a decision on where per-user credentials live — Geti has no per-user
   secrets store today, and job params are persisted, so a new secrets mechanism would be required. Which
   model should v1 ship with — and what destination authorization should gate the shared-token model, e.g. an
   administrator-configured namespace allowlist, a dedicated export permission, and/or audit logging of which
   user exported which project to which repository?
5. **License on the generated card.** v1 omits `license` and leaves it to the user on the Hub. Should the
   request/UI accept a license identifier instead (the sink already supports it)?
6. **Single v1 layout vs `datasets`-native layout.** Native getidata layout only (lossless, thin sink, no
   viewer), or should v1 also produce a `datasets`-native layout for the Hub viewer (heavy dependency, lossy
   schema projection for detection/segmentation)? Proposal: native only in v1; revisit if users ask for the
   viewer.
7. **Subset naming.** Geti's `TRAINING`/`VALIDATION`/`TESTING` are preserved as-is and reported on the card.
   Should the Parquet also carry Hub-conventional `train`/`validation`/`test` names?
8. **Size caps.** `upload_folder` handles large files natively and no Geti-side cap is proposed beyond the
   existing resource behavior (the staging area is not used; the export goes to a temporary directory). Is a
   documented practical limit wanted?

---

## 10. Out of scope

- Import *from* the Hugging Face Hub (dataset staging from a Hub repository).
- A `datasets`-native layout, dataset previews in the Hub viewer, and any use of the `datasets` library.
- Per-user token storage, a credential store, OAuth flows, or organization-level Hub configuration UI.
- Hub-side dataset search, browsing, or listing within Geti.
- Per-file upload progress surfaced in the job progress (possible later via `upload_folder` callbacks).
- Changes to the existing zip export formats, the staging area, or the import paths.
