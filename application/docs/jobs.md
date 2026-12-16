# Jobs

See the [Jobs API](./api.md#jobs) to submit jobs, check their status, or follow their logs.

## Why is my training job waiting?

Geti™ queues a training job when all training slots are in use, even if the GPU you selected is idle.
By default, all projects share one slot. Other job types, such as dataset exports, do not use training slots.

To increase the limit, see [Parallel training on multiple GPUs](./install.md#parallel-training-on-multiple-gpus).
