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
- **Dataset viewer.** What the Hub's online viewer does with a Geti export tree is empirical, so the actual
  trees were tested: a synthetic detection dataset was exported in every format, zipped and unzipped, and each
  tree was pushed to its own throwaway Hub repository to see what the viewer recognizes.

| Export tree          | Viewer result                                                                                    |
| -------------------- | ------------------------------------------------------------------------------------------------ |
| Geti, unzipped       | Recognized: one split per subset, images render in the preview; the Parquet table is not shown   |
| COCO, unzipped       | Recognized: one split per subset, images render in the preview; annotations are not shown        |
| YOLO, unzipped       | Recognized, but the preview shows the label `.txt` files as raw text rows — not a usable preview |
| VOC, zipped/unzipped | Split names picked up, rows fail to render                                                       |
| Any format, zipped   | Picked up as a single split, rows fail to render                                                 |

  So image previews work out of the box for the two formats users are most likely to reach for (the lossless
  Geti layout and COCO), and no tree gets annotation previews. Viewer support is **nice-to-have and
  non-blocking** (review); the data itself is fully usable regardless — Geti-layout repositories load in any
  Parquet reader (including over `hf://` URIs) and round-trip losslessly back into Geti; COCO/YOLO/VOC
  repositories load in the ecosystem's standard tools, which is the point of choosing those formats.

Whether to also produce a canonical `datasets` layout (which would guarantee previews and annotation columns
at the cost of the heavy `datasets` dependency and a lossy schema projection for boxes/polygons) is **out of
scope for v1** and captured as a follow-up (section 9, item 6).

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

**License is an optional free-text export parameter** (review). Geti cannot know under which terms a user may
distribute their data, so nothing is enforced: when the field is left blank the generated card ships without a
`license` key and the user can still set it on the Hub, where it is a first-class editable field; when the user
types a license (e.g. "Apache 2.0"), the value is passed through as-is onto the card — no SPDX validation in v1.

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

- The Hub-specific parameters ride in a destination model with separate fields, so each one validates on its
  own (review):

```python
class HFDatasetExportDestination(BaseModel):
    repository_owner: str = Field(min_length=1, description="Hub namespace: a personal account or organization")
    dataset_name: str = Field(min_length=1, description="Dataset repository name")
    private: bool = Field(True, description="Whether the created repository is private")
    license: str | None = Field(None, description="Optional free-text license recorded on the dataset card")
    api_key: SecretStr = Field(..., description="Hub access token supplied with the request")

    @field_serializer("api_key", when_used="json")
    def serialize_api_key(self, value: SecretStr | None, info: SerializationInfo) -> str | None:
        if value is None:
            return None
        if (info.context or {}).get("reveal_secrets"):
            return value.get_secret_value()
        return "**********"
```

  The repository ID is composed at submission as `f"{repository_owner}/{dataset_name}"`, after both fields pass
  the Hub's identifier rules (letters, digits, `_`, `-`, `.`) — there is no bare-name resolution against the
  token owner's namespace, so the UI can preview the exact target before submission ("Your dataset will be
  published as `acme/fruits-coco`", review). The `api_key` rides as a `SecretStr` with the masked-serialization
  pattern of the Roboflow import design
  ([roboflow-universe.md, section 3.6](roboflow-universe.md#36-credentials-and-worker-serialization)):
  ordinary JSON serialization stays masked, and the plain value is revealed only in the worker IPC payload
  (section 5).

- `ExportDatasetJobParams` gains `destination: ExportDestination = ExportDestination.ZIP` and
  `hf_destination: HFDatasetExportDestination | None = None`, validated with the existing `model_validator`
  style: `hf_destination` is **required iff** `destination` is `huggingface` — a Hugging Face export without
  the destination details, or destination details attached to a zip export, is rejected. The chosen
  `export_format` continues to be validated by the existing `VALID_FORMATS_PER_TASK` rules, independently of
  the destination.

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
      "repository_owner": "acme",
      "dataset_name": "fruits-coco",
      "private": true,
      "license": "Apache 2.0",
      "api_key": "hf_..."
    }
  }
}
```

`destination` defaults to `zip`, so every existing request behaves exactly as before. The repository target is
given as separate `repository_owner` and `dataset_name` fields (review) and composed into the repository ID at
submission; visibility defaults to `private: true` and creation to `create_repo: true` (review). The `api_key`
is accepted once, masked immediately in every serialized form, and never echoed back in a response. Submission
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
    User->>UI: Pick format (e.g. COCO) and destination = Hugging Face, enter owner, dataset name, visibility, license + access token
    UI->>API: POST /api/jobs (export_dataset + destination + hf_destination)
    API-->>UI: 202 JobView
    API->>Job: Existing export job with destination params (api_key masked in job records, revealed only to the worker)
    Job->>Job: Load dataset, apply filters (existing prepare step)
    Job->>Sink: upload_dataset_to_huggingface(dataset, export_format, repo_id, token=api_key, ...)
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
    dataset, export_format, repo_id, *, token, endpoint=None,
    private=True, create_repo=True, revision="main", license=None,
) -> str  # returns the repository URL
```

The sink's input is an **unzipped** dataset: `export_format` selects which of getidata's existing exporters
materializes the format's file tree in a temporary directory — the same tree the zip writer produces — and the
sink uploads that folder; no archive is ever created on the Hub path. `repo_id` (composed from the request's
`repository_owner`/`dataset_name` fields) is validated against the Hub's identifier rules (letters, digits,
`_`, `-`, `.`; exactly one `/` separator; no leading punctuation) **before** any Hub call. `token` is required
and comes from the request's masked `api_key` (see section 5) — the sink never reads credentials from the
server environment. `endpoint` defaults to the public Hub; pointing it at a Hub-compatible enterprise
deployment is supported. Both Hub calls pass `repo_type="dataset"` explicitly — `HfApi` otherwise defaults to
model repositories, and the dataset type is what produces the `datasets/` repository URL and Hub behavior.

### 4.5 Rejected alternatives

| Alternative                                         | Why rejected                                                                                                                                                                |
| --------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A separate `upload_dataset_to_huggingface` job type | Duplicates the load/filter/validate half of `ExportDataset` and forks the UI dialog for no user-visible benefit.                                                            |
| Hugging Face as a `DatasetFormat` member            | It is a delivery destination, not a disk format: detection could never find it, and it would couple the format and destination decisions the review asked to keep separate. |
| Uploading only the native getidata layout           | Interoperability dead-end: no ecosystem tool consumes the getidata tree, whatever the viewer does with it — the format choice belongs to the user (review feedback).        |
| Building the upload on the `datasets` library       | Heavy dependency and needs a lossy schema projection for boxes/polygons; kept as a follow-up instead.                                                                       |

---

## 5. Authentication

The Hub access token is supplied **per request by the user** and is never stored by Geti (review). This is the
same pattern as the Roboflow import's credentials
([roboflow-universe.md, section 3.6](roboflow-universe.md#36-credentials-and-worker-serialization)): the token
arrives as the `api_key` field of `hf_destination`, rides in the job params as a pydantic `SecretStr`, and is
serialized with a masked `field_serializer` — ordinary JSON serialization yields `"**********"`, and the plain
value is revealed only in the worker IPC payload, which is produced by `to_ipc_json()` with the
`reveal_secrets` serialization context. Concretely: the token appears in no database record, no persisted job
record, and no log line; the worker uses it for the upload and releases it.

This deliberately replaces the earlier server-environment proposal (`HF_TOKEN` on the server, resolved by
`huggingface_hub`): requiring an environment variable means only users with direct access to the Geti server
can configure exports, which is not the case for hosted or managed deployments (review). Per-request tokens
also fix the shared-identity problem outright — every upload runs under, and is attributed to, the requesting
user's own Hub identity, and no user can direct project data to a namespace their own token cannot write to.
No per-user credential store is needed, because nothing is stored.

The UI asks for the token in the dialog (password-type field, "Hugging Face access token") so users are not
surprised by which Hub identity owns the upload. Where Geti deployments do control the server environment, an
operator can still paste a shared deployment token into the field — the mechanism is unchanged from the user's
point of view.

---

## 6. Proposed UX flow

The feature lives entirely inside the existing export dialog; there is no new screen or job-list surface. The
dialog gains a **destination** radio group next to the existing format selection:

```text
Export dataset
Format        ( ) Geti    (•) COCO    ( ) YOLO
Destination   ( ) Zip archive    (•) Hugging Face

Hugging Face repository
Repository owner      [ acme                                       ]
Dataset name          [ fruits-coco                                ]
Visibility            (•) Private (recommended)    ( ) Public
License (optional)    [ Apache 2.0                                 ]
Access token          [ ********                                   ]

                      Your dataset will be published as `acme/fruits-coco`.

              The dataset is uploaded as a Hugging Face dataset repository
              under the Hub identity of the access token provided above.

                              [Cancel] [Export]
```

Behavior:

- **Destination defaults to Zip archive** — the dialog's behavior is unchanged until the user actively picks
  Hugging Face, and existing muscle memory and screenshots stay valid.
- Selecting **Hugging Face** reveals the repository fields (review): **Repository owner** and **Dataset
  name** as separate required text fields, a visibility radio group defaulting to **Private (recommended)**,
  an optional free-text **License** field, and a password-type **Access token** field. A live preview line
  composes the target as the user types ("Your dataset will be published as `acme/fruits-coco`"). The
  repository fields apply to whichever format is selected; they are destination properties, not format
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
- No client-side repository prevalidation beyond the field-level checks in v1 — the server-side identifier
  validation plus the Hub's own error are the remaining validation surface.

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

| Layer             | Coverage                                                                                                                                                                                                                                                                                                                                                                                 |
| ----------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| getidata sink     | Repo-ID pattern accept/reject; card front matter (splits, tags, license handling); lazy-import error; invalid repo id rejected before any Hub call; format tree + card + media present in the uploaded folder (per format); `create_repo=False` skips creation; custom endpoint forwarded; returned URL shape.                                                                           |
| Backend models    | `destination` defaults to zip; `hf_destination` required for `huggingface` and rejected for zip; format×destination combinations validated against `VALID_FORMATS_PER_TASK`; per-field validation of `repository_owner`/`dataset_name` and composed repository ID; `api_key` masked in ordinary JSON serialization and revealed only under `reveal_secrets`; defaults (private, create). |
| Backend API       | `202` with destination fields forwarded into job params; missing `hf_destination` rejected with `400` and no job submitted; the response and job records never contain the plain `api_key`; format-only requests unchanged.                                                                                                                                                              |
| Backend execution | Upload step calls the sink with the chosen format and destination; missing-destination guard; `execute()` branches to the upload and skips the staging-area export when destination is `huggingface`.                                                                                                                                                                                    |
| UI                | Destination radio with Zip preselected; repository owner/name/visibility/license/token fields appear on selecting Hugging Face and apply to any format; live preview line composes the repository ID as the user types; format warnings driven by format only; request body carries `destination` + `hf_destination` (token never logged client-side).                                   |
| i18n              | The locale/translation suites keep the new English keys consistent (no unused/duplicated keys, full coverage).                                                                                                                                                                                                                                                                           |

Suite results quoted from the reference implementation (which predates the format×destination revision and
will be updated with it): getidata **814 passed**, backend **1824 passed**, the export-dialog suite **17
passed**, and the i18n suites **54 passed** — all green, zero network.

A **live end-to-end check** remains a follow-up: an opt-in test (not part of CI) that uploads a tiny dataset to
a throwaway Hub repository using a single-purpose token, verifies the rendered card and repository content,
exercises the failure paths (bad token, missing repo with `create_repo=False`), and deletes the repository.

---

## 9. Open questions

These are the points where maintainer input was wanted; each carried a proposal so the answers only needed to
confirm or redirect. Items 1–5 and 8 are **resolved by review**; the remaining two stay open.

1. **Create vs require-existing repository — RESOLVED (review):** `create_repo=True` (private) — create a new
   repository if it does not already exist.
2. **Repository-ID UX — RESOLVED (review):** separate `Repository owner` and `Dataset name` fields with a live
   preview of the composed repository ID, instead of a single free-text field. Validation is per field; no
   `whoami` round trip on the request path.
3. **Visibility default — RESOLVED (review):** private, marked as recommended in the UI.
4. **Token model — RESOLVED (review):** per-request user tokens, propagated to the worker with the Roboflow
   import's masked `SecretStr` serialization (section 5). No shared server identity, no credential store.
5. **License on the generated card — RESOLVED (review):** optional free-text license field on the request and
   in the dialog; blank means the card ships without a `license` key.
6. **Hub viewer support (nice-to-have, non-blocking — review).** The viewer is not a requirement for v1; what
   it renders for each export tree is an empirical question, and an experiment with actual Geti-exported trees
   (every format, zipped and unzipped) is recorded in section 2. Gaining guaranteed previews would mean
   producing a canonical `datasets` layout alongside the chosen format's tree: a heavy dependency and a lossy
   schema projection for boxes/polygons. Proposal: v1 ships format-native trees; the viewer stays a follow-up
   if users ask for it.
7. **Subset naming.** Geti's `TRAINING`/`VALIDATION`/`TESTING` are preserved as-is and reported on the card.
   Should the exported data also carry Hub-conventional `train`/`validation`/`test` names?
8. **Size caps — RESOLVED (review):** no Geti-side cap is enforced (review); `upload_folder` handles large
   files natively and the staging area is not used.

---

## 10. Out of scope

- Import *from* the Hugging Face Hub (dataset staging from a Hub repository).
- A `datasets`-native layout and guaranteed dataset previews in the Hub viewer (nice-to-have follow-up,
  section 9 item 6); any use of the `datasets` library.
- Storage of per-user tokens beyond the lifetime of a job, a credential store, OAuth flows, or
  organization-level Hub configuration UI.
- Hub-side dataset search, browsing, or listing within Geti.
- Per-file upload progress surfaced in the job progress (possible later via `upload_folder` callbacks).
- Changes to the existing zip export formats, the staging area, or the import paths.
