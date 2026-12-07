# Hugging Face Hub dataset export

- Scope: `libraries/getidata/` (upload sink), `application/backend/` (export job + API), `application/ui/` (export dialog).
- Supersedes: nothing.
- Related docs: [Dataset import & export](dataset-ie.md), [Datasets](dataset.md), [Jobs](jobs.md), [API](api.md).
- Status: proposed design; this document does not enable the feature. Revised after review to separate **format**
  and **destination**: the export format stays user-selectable from the existing options, and Hugging Face is a
  *destination* next to the zip archive, not a format. The design is informed by a working reference
  implementation, so the schemas, validators, and flow described below are validated shapes rather than guesses;
  the implementation will be offered as a follow-up PR once this document is agreed.
- Issue: #6603. Structure reference: the Roboflow Universe import design (#7979).

---

## 1. Context

Geti users should be able to push a project's dataset to a [Hugging Face Hub](https://huggingface.co) dataset
repository directly from the export dialog, without the manual "download zip, upload to the Hub" round trip.
The Hub is a natural destination for sharing and versioning datasets, but today the only supported path is an
intermediate archive download.

Hugging Face is an upload *destination*, not a disk format. A Hub dataset repository is a plain git repository
with conventions for metadata (the README dataset card); nothing forces a particular on-disk layout. The design
therefore keeps the two concerns separate: the user picks the **format** from the options Geti already offers
(Geti, COCO, YOLO, VOC), and independently picks the **destination** — the existing zip archive, or a Hugging
Face dataset repository. When the destination is the Hub, the job materializes the chosen format's file tree
(the same tree the zip contains) into a temporary directory and uploads it, instead of writing an archive to
the staging area.

### Current code and constraints

- [Dataset export](../backend/app/execution/dataset_export/export.py) is a single job type
  (`export_dataset`) that loads a project's dataset as a getidata `Dataset`, applies optional filtering
  (labels, subsets, unannotated items), and writes the result to the staging area in the requested
  [`DatasetFormat`](../backend/app/models/dataset.py).
- `VALID_FORMATS_PER_TASK` in [the export job params](../backend/app/models/jobs/export_dataset_job.py)
  restricts the offered formats per task type; lossy formats (COCO, YOLO, VOC) cannot represent videos, empty
  labels, or subset information, which the UI surfaces as warnings.
- getidata's native layout (`data.parquet` + `metadata.json` + media files, produced by its `export_dataset()`)
  round-trips losslessly back into Geti; the COCO/YOLO/VOC trees are the widely-adopted sharing formats. Which
  one a user wants depends on what the dataset is for — Geti-to-Geti transfer favors the Geti format, sharing
  with the wider ecosystem favors COCO/YOLO/VOC — so the choice stays with the user.
- The backend already talks to the Hub: `huggingface-hub` is a direct backend dependency (model base-weights
  integration), and Geti's established secrets pattern (MQTT, IP-camera credentials) is to read credentials from
  the server environment at use time rather than store them in the database.

---

## 2. Supported tasks, formats, and destination

The **format** is chosen from the options the export dialog already offers, with the existing
`VALID_FORMATS_PER_TASK` restrictions per task type — the Hub destination adds no format-specific constraints of
its own and is offered for every task type that supports export:

| Task type                                | Formats offered (unchanged)                 | Hub destination |
| ---------------------------------------- | ------------------------------------------- | --------------- |
| Classification (single- and multi-label) | Geti, COCO, YOLO (per existing constraints) | Yes             |
| Detection                                | Geti, COCO, YOLO, VOC (per existing rules)  | Yes             |
| Instance segmentation                    | Geti, COCO, VOC (per existing rules)        | Yes             |

The existing format warnings (videos / empty labels / subsets for the lossy formats) keep applying exactly as
they do today, driven by the chosen format regardless of the destination.

### What the repository contains

The repository contains exactly the file tree of the chosen format — the same tree the corresponding zip
archive contains — plus a generated README dataset card (see section 3). For the **Geti** format that is the
native layout:

```text
<repo_id>/
├── README.md        # generated dataset card (all formats)
├── data.parquet     # the dataset table; media paths are relative to the repository root
├── metadata.json    # schema and category (label) definitions
├── images/          # exported media files
└── videos/          # when the dataset contains videos
```

For **COCO / YOLO / VOC** it is the format's standard tree (annotation files, label lists, and media folders)
exactly as the zip archive contains it, plus the same generated README card — so the repository loads directly
in the ecosystem's standard tools.

### Hugging Face conventions and limitations

The Hub does not force a file layout on dataset repositories: any files are accepted, and metadata travels in
the README dataset card. Two conventions are relevant:

- **Dataset card.** A `README.md` with YAML front matter is the Hub's metadata convention (license, dataset
  info, tags). The upload generates this card automatically for every format; see section 3.
- **Dataset viewer.** The Hub's online viewer only renders repositories that follow the data-file conventions
  recognized by the `datasets` library (e.g. `ImageFolder`, or split-named Parquet files with image/label
  columns). **None of the Geti export trees follow those conventions** — neither the native Geti layout nor
  COCO/YOLO/VOC file trees — so v1 repositories will not get rendered image/annotation previews on the Hub,
  whatever format is chosen. The data itself is fully usable: Geti-layout repositories load in any Parquet
  reader (including over `hf://` URIs) and round-trip losslessly back into Geti; COCO/YOLO/VOC repositories
  load in the ecosystem's standard tools, which is the point of choosing those formats.

Whether to also produce a `datasets`-native layout (which would gain the viewer at the cost of the heavy
`datasets` dependency and a lossy schema projection for boxes/polygons) is **out of scope for v1** and captured
as a follow-up (section 9, item 6).

### Limitations vs the current zip-only export

The differences are all in the destination:

- No archive is written to the Geti staging area when the Hub is chosen; the only output is the Hub repository.
  Users who want a local zip keep the existing behavior — it remains the default destination.
- The upload requires outbound network access from the Geti server to the Hub (or a Hub-compatible endpoint),
  which the zip destination does not.
- Re-import into Geti uses the Hub download + existing import path rather than a single staging upload.

---

## 3. License and metadata

Each upload generates a **README dataset card** from the dataset itself: YAML front matter with the split sizes
(per-subset `num_examples`, total — recorded for every format, from the dataset object rather than the on-disk
tree), a `geti` tag, and a body documenting the repository layout for the chosen format, the label names, the
feature schema, and how to load or re-import the data. The card is regenerated on every export, so it always
matches the uploaded data.

**License is deliberately not set.** Geti cannot know under which terms a user may distribute their data, so the
card ships without a `license` key and the user sets it on the Hub, where it is a first-class editable field.
The sink accepts an optional `license` parameter, but v1 does not expose it in the API or UI. Whether to expose
it (and where) is an open question (section 9, item 5).

**Subset names** in the card's split info use Geti's terms (`TRAINING` / `VALIDATION` / `TESTING`) and, for the
Geti format, the Parquet table keeps the subset field as-is. The Hub's own conventions (`train` / `validation` /
`test`) are not applied; this is an open question (section 9, item 7).

---

## 4. Proposed API changes

The change is additive and reuses the existing `export_dataset` job end to end. The format surface is
untouched; a new independent destination dimension rides along.

### 4.1 Backend models

- `DatasetFormat` is unchanged. A new destination enum covers the delivery mechanism:

```python
class ExportDestination(str, Enum):
    ZIP = "zip"                  # today's behavior: archive in the staging area
    HUGGINGFACE = "huggingface"  # upload the format tree to a Hub dataset repository
```

- The Hub-specific parameters ride in a destination model:

```python
class HFDatasetExportDestination(BaseModel):
    repo_id: str = Field(min_length=1, description="Hub repository ID in 'namespace/name' or bare 'name' form")
    private: bool = Field(True, description="Whether the created repository is private")
    create_repo: bool = Field(True, description="Whether to create the repository when it does not exist")
```

- `ExportDatasetJobParams` gains `destination: ExportDestination = ExportDestination.ZIP` and
  `hf_destination: HFDatasetExportDestination | None = None`, validated with the existing `model_validator`
  style: `hf_destination` is **required iff** `destination` is `huggingface` — a Hugging Face export without
  the destination details, or destination details attached to a zip export, is rejected. The chosen
  `export_format` continues to be validated by the existing `VALID_FORMATS_PER_TASK` rules, independently of
  the destination.

The token is deliberately not part of this model (see section 5).

### 4.2 API request

The export request gains optional `destination` and `hf_destination` fields in its parameters; the router maps
them onto the job params model and the request is rejected with HTTP 400 when the combination is invalid.

```json
{
  "job_type": "export_dataset",
  "project_id": "103b9b76-ada6-4381-91bf-fa315fe5cb66",
  "parameters": {
    "export_format": "coco",
    "filters": { "labels": ["person", "car"] },
    "destination": "huggingface",
    "hf_destination": {
      "repo_id": "my-user/my-dataset",
      "private": true,
      "create_repo": true
    }
  }
}
```

`destination` defaults to `zip`, so every existing request behaves exactly as before. `repo_id` is a Hub
repository ID: `namespace/name`, or a bare name that the Hub resolves against the token owner's namespace.
Visibility and creation default to `private: true` and `create_repo: true`. Submission returns the existing
`202` job response; the job is polled and cancelled through the existing job endpoints.

### 4.3 Execution flow

```mermaid
sequenceDiagram
    actor User
    participant UI as Geti client
    participant API as Jobs API
    participant Job as export_dataset job
    participant Sink as getidata upload sink
    participant Hub as Hugging Face Hub
    User->>UI: Pick format (e.g. COCO) and destination = Hugging Face, enter repo id + visibility
    UI->>API: POST /api/jobs (export_dataset + destination + hf_destination)
    API-->>UI: 202 JobView
    API->>Job: Existing export job with destination params
    Job->>Job: Load dataset, apply filters (existing prepare step)
    Job->>Sink: upload_dataset_to_huggingface(dataset, export_format, repo_id, ...)
    Sink->>Sink: materialize the format tree in a temp dir + generate README card
    Sink->>Hub: create_repo (repo_type="dataset", unless disabled) + upload_folder (repo_type="dataset")
    Sink-->>Job: repository URL
    Job-->>UI: DONE, pinned message with the repository URL
```

Inside the job, the existing load/filter/empty-check steps run unchanged. When the destination is
`huggingface`, a single new step replaces the staging-area write: it calls the getidata sink (below), which
materializes the chosen format's file tree into a temporary directory (the same tree the zip writer produces),
generates the dataset card, creates the dataset repository if needed (`repo_type="dataset"`,
`exist_ok=True`), uploads the folder to it, and returns the repository URL. The job pins the URL returned by
the sink in its final message (on the public Hub, `https://huggingface.co/datasets/<repo_id>`, derived from the
endpoint the sink used rather than interpolated from the request); nothing is written to the staging area. An
empty-after-filters dataset short-circuits exactly as it does today, without contacting the Hub.

`create_repo` runs before the transfer, so a failed or cancelled upload can leave an empty (private) repository
behind. Re-running the export is safe: creation is idempotent, and the upload passes `delete_patterns` so the
repository ends up an exact mirror of the latest export — `upload_folder` on its own only adds and updates
files, which would leave stale media behind after a re-export that contains fewer samples. The consequence of
the mirror semantics: files a user added to the repository by hand are also removed by the next export; the
repository is treated as export-owned.

### 4.4 getidata upload sink

A new `getidata.huggingface` module provides the sink; getidata's on-disk `DataFormat` registry is untouched
(the destination is not a detectable disk format). Conceptual signature:

```python
upload_dataset_to_huggingface(
    dataset, export_format, repo_id, *, token=None, endpoint=None,
    private=True, create_repo=True, revision="main", license=None,
) -> str  # returns the repository URL
```

`export_format` selects which of getidata's existing exporters materializes the tree. `repo_id` is validated
against the Hub's identifier rules (letters, digits, `_`, `-`, `.`; at most one `/` separator; no leading
punctuation) **before** any Hub call. `token` and `endpoint` default to `None`, which lets `huggingface_hub`
resolve the token (see section 5) and the public Hub endpoint; pointing `endpoint` at a Hub-compatible
enterprise deployment is supported. Both Hub calls pass `repo_type="dataset"` explicitly — `HfApi` otherwise
defaults to model repositories, and the dataset type is what produces the `datasets/` repository URL and Hub
behavior.

### 4.5 Rejected alternatives

| Alternative                                         | Why rejected                                                                                                                                                                |
| --------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A separate `upload_dataset_to_huggingface` job type | Duplicates the load/filter/validate half of `ExportDataset` and forks the UI dialog for no user-visible benefit.                                                            |
| Hugging Face as a `DatasetFormat` member            | It is a delivery destination, not a disk format: detection could never find it, and it would couple the format and destination decisions the review asked to keep separate. |
| Uploading only the native getidata layout           | Interoperability dead-end: no ecosystem tool consumes the getidata tree, and it gets no Hub viewer either — the format choice belongs to the user (review feedback).        |
| Building the upload on the `datasets` library       | Heavy dependency and needs a lossy schema projection for boxes/polygons; kept as a follow-up instead.                                                                       |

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

The feature lives entirely inside the existing export dialog; there is no new screen or job-list surface. The
dialog gains a **destination** radio group next to the existing format selection:

```text
Export dataset
Format        ( ) Geti    (•) COCO    ( ) YOLO
Destination   (•) Zip archive    ( ) Hugging Face

Hugging Face repository ID
               [ namespace/dataset-name                          ]
Visibility    (•) Private (recommended)    ( ) Public

              The dataset is uploaded as a Hugging Face dataset repository.
              The upload uses the Hugging Face access token configured on the server.

                              [Cancel] [Export]
```

Behavior:

- **Destination defaults to Zip archive** — the dialog's behavior is unchanged until the user actively picks
  Hugging Face, and existing muscle memory and screenshots stay valid.
- Selecting **Hugging Face** reveals a repository-ID text field (placeholder `namespace/dataset-name`,
  required) and a visibility radio group defaulting to **Private (recommended)**. The repository-ID and
  visibility fields apply to whichever format is selected; they are destination properties, not format
  properties.
- The format list and its warnings behave exactly as today: the lossy-format warnings (videos / empty labels /
  subsets) appear for COCO/YOLO/VOC and are suppressed for Geti, regardless of destination.
- The Hub destination is offered for all task types that support export, including multi-label classification
  (no single-label constraint is introduced by the destination).
- Submitting sends the normal export request plus `destination` and `hf_destination`; the server-side defaults
  fill `create_repo`. The job then appears in the existing jobs list like any export; on success its pinned
  message shows the repository URL. There is no download action, since no staging artifact is produced.
- English strings ship first (`dataset.export.destination.*`, `dataset.export.huggingFace.*`); the remaining
  locales follow the project's existing translation practice.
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

| Layer             | Coverage                                                                                                                                                                                                                                                                                                       |
| ----------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| getidata sink     | Repo-ID pattern accept/reject; card front matter (splits, tags, license handling); lazy-import error; invalid repo id rejected before any Hub call; format tree + card + media present in the uploaded folder (per format); `create_repo=False` skips creation; custom endpoint forwarded; returned URL shape. |
| Backend models    | `destination` defaults to zip; `hf_destination` required for `huggingface` and rejected for zip; format×destination combinations validated against `VALID_FORMATS_PER_TASK`; defaults (private, create); non-empty repo id.                                                                                    |
| Backend API       | `202` with destination fields forwarded into job params; missing `hf_destination` rejected with `400` and no job submitted; format-only requests unchanged.                                                                                                                                                    |
| Backend execution | Upload step calls the sink with the chosen format and destination; missing-destination guard; `execute()` branches to the upload and skips the staging-area export when destination is `huggingface`.                                                                                                          |
| UI                | Destination radio with Zip preselected; repository-ID and visibility fields appear on selecting Hugging Face and apply to any format; format warnings driven by format only; request body carries `destination` + `hf_destination`; token note visible.                                                        |
| i18n              | The locale/translation suites keep the new English keys consistent (no unused/duplicated keys, full coverage).                                                                                                                                                                                                 |

Suite results quoted from the reference implementation (which predates the format×destination revision and
will be updated with it): getidata **814 passed**, backend **1824 passed**, the export-dialog suite **17
passed**, and the i18n suites **54 passed** — all green, zero network.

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
6. **Hub viewer support (follow-up, proposed out of scope for v1).** No Geti export tree — native Geti or
   COCO/YOLO/VOC — follows the `datasets` library's data-file conventions, so none get the Hub's online
   preview. Gaining it would mean producing a canonical `datasets` layout alongside (or instead of) the
   chosen format's tree: a heavy dependency and a lossy schema projection for boxes/polygons. Proposal: v1
   ships format-native trees only, and viewer support is a separate follow-up if users ask for it.
7. **Subset naming.** Geti's `TRAINING`/`VALIDATION`/`TESTING` are preserved as-is and reported on the card.
   Should the exported data also carry Hub-conventional `train`/`validation`/`test` names?
8. **Size caps.** `upload_folder` handles large files natively and no Geti-side cap is proposed beyond the
   existing resource behavior (the staging area is not used; the export goes to a temporary directory). Is a
   documented practical limit wanted?

---

## 10. Out of scope

- Import *from* the Hugging Face Hub (dataset staging from a Hub repository).
- A `datasets`-native layout, dataset previews in the Hub viewer, and any use of the `datasets` library
  (follow-up, section 9 item 6).
- Per-user token storage, a credential store, OAuth flows, or organization-level Hub configuration UI.
- Hub-side dataset search, browsing, or listing within Geti.
- Per-file upload progress surfaced in the job progress (possible later via `upload_folder` callbacks).
- Changes to the existing zip export formats, the staging area, or the import paths.
