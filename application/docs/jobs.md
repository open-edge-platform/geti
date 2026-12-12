# Jobs

## Roboflow Universe staging

`POST /api/staged_datasets:from-provider` starts a `stage_dataset_from_provider` job. Follow it with
`GET /api/jobs/<id>` or the status stream at `GET /api/jobs/<id>/status`. Request cancellation with
`POST /api/jobs/<id>:cancel`. The job reports `CANCELLING` while cancellation is in progress.

When the job reaches `DONE`, its reserved `staged_dataset_id` identifies a validated archive. The UI then
submits `prepare_dataset_for_import` and opens the review step after preparation succeeds. Confirming the
review starts a separate import job for the selected destination. See [Dataset import](dataset-ie.md#dataset-import).
