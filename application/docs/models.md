# Model management

Models are the core component of the [inference pipeline](pipeline.md) in Geti, responsible for generating
predictions on the input data. This document explains how models are created, managed and used in Geti workflows.

## Core concepts

In Geti, several key concepts are used to describe and manage models:

- **Model architecture**: The design and structure of a neural network, such as YOLO, ResNet, or EfficientNet.
  The architecture defines the layers, connections, and computational graph, but does not include any learned parameters.

- **Model revision**: A specific instance of a model architecture that has been fine-tuned on a particular dataset
  with a specific configuration. Each model revision corresponds to a set of weights and training artifacts, along with
  metadata about the training process. Model revisions are versioned, allowing users to track the evolution of models.

- **Model weights**: The learned parameters of a neural network, obtained through training.
  Weights determine how the model processes input data and generates predictions.

- **Model manifests**: A set of YAML files that describe the available model architectures, their capabilities,
  configurable parameters and other properties such as the URL to download the pre-trained weights.
  Model manifests are used internally by the app to populate the list of architectures available for training.

> [!NOTE]
> The term "model" alone can be ambiguous. Unless otherwise specified, in this document "model" always refers to a
> model revision — a trained, versioned instance of a model architecture ready for deployment in the inference pipeline.

![Model concepts](media/model-concepts.jpg)

## Model lifecycle

The lifecycle of a model revision in Geti consists of several key stages:

1. **Task selection during project creation**: When creating a project, the user selects the machine learning task
   (e.g., classification, object detection, semantic segmentation). This determines the type of model architectures
   available for the project.

2. **Selection of architecture, training configuration, and base model**: Before training, the user chooses a suitable
   model architecture (such as YOLO, EfficientNet) and configures training parameters (e.g., learning rate, augmentations).
   The user also selects a base model for fine-tuning, which can be a public pre-trained model or an existing model
   revision from the same project.

3. **Training**: The selected model is fine-tuned using OTX (OpenVINO Training Extensions), the open-source framework
   which implements the actual model and relative training pipeline in PyTorch. During training, the model learns from
   the dataset annotations to predict the specific classes of the project. The training process produces a bunch of
   artifacts, including the trained weights, logs, and metrics.

4. **Model conversion**: After training, the model weights are converted from PyTorch format to OpenVINO Intermediate
   Representation (IR) format, for efficient inference on Intel hardware.

5. **Evaluation**: The converted model is evaluated on validation data to assess its accuracy and performance.
   Evaluation results help determine whether the model is ready for deployment or requires further fine-tuning.

6. **Enablement in the inference pipeline**: Once validated, the model revision can be manually enabled in the project's
   inference pipeline. The selected model is then used to generate real-time predictions on the incoming data stream.

7. **Model or weight removal**: Eventually, after the model is no longer needed or a more recent and accurate revision
   becomes available, the user may decide to delete the model revision or just its weights to free up storage space.
   Deleted models are no longer available for inference or further training.

## Model versioning

When users want to create a new model revision, they can choose any architecture compatible with the task, as well as
the base model to fine-tune from. Such weights can be either from a public pre-trained model or from an existing
model revision in the same project. In the latter case, a parent-child relationship is established between the two
model revisions; these links form a versioning chain that allows users to track the evolution of models over time.
Revisions trained from scratch, namely from the pre-trained weights, do not have a parent model. A model revision may
be used as a base for multiple new model revisions, allowing users to experiment with different training configurations.

Since the dataset can evolve over time as new annotations are added or existing ones modified, each model revision
is tied to a [dataset revision](dataset.md#dataset-revisions), that is an immutable snapshot of the dataset at the
time of training. Different model revisions usually correspond to different dataset revisions, but it is possible
to train multiple model revisions on the same dataset revision (e.g., to compare different architectures or training
settings on the same data).

![Model and dataset versioning](media/model-and-dataset-revisions.jpg)

## Storage

### Database

The metadata of each model revision is stored in the database in a table called `model_revisions`. It includes:

- Unique identifier of the model revision
- Identifier of the project
- Architecture type
- Training status and start/end timestamps
- Labels (classes) the model was trained on
- Dataset revision used for training
- Parent model revision (if any)
- Status of the binary weights (available or deleted)

Models are referenced by id in other tables too:

- `pipelines` to indicate which model is currently enabled for inference
- `evaluations` to store evaluation results for each model

### Objects

Weights and artifacts relative to each model revision are stored as files in the filesystem, and organized as follows:

```
BASE_DATA_DIR/
├─ projects/
│  ├─ 0cd6adee-8887-45d9-ae46-b90a214bb1ea/
│  │  ├─ models/
│  │  │  ├─ 6b7bb928-5d6f-46ea-8fd2-5ce80dd1e12b/
│  │  │  │  ├─ model.pt                # PyTorch weights after training
│  │  │  │  ├─ model.xml               # OpenVINO IR model (XML), converted from model.pt
│  │  │  │  ├─ model.bin               # OpenVINO IR weights (BIN)
│  │  │  │  ├─ training_metrics.json   # Training metrics logged during training (e.g. accuracy, loss)
│  │  │  │  ├─ training.log            # Training log file
```

Since model revisions can be large, users may choose to delete the weights of a model revision when no longer needed,
freeing up disk space while retaining the metadata in the database for tracking purposes.

The filesystem is also used to cache the pre-trained weights. When training a model architecture for the first time,
the server downloads on the fly the corresponding base weights, if not already available locally, fetching them from
a public internet archive. In case of offline deployment (no internet connection), the admin must manually upload the
weights into the data folder, at least for the models he intends to train.

The weights are grouped by task type and architecture, as shown below:

```
BASE_DATA_DIR/
├─ pretrained_weights/
│  ├─ classification/
│  ├─ detection/
│  │  ├─ Custom_Object_Detection_YOLOX/
|  │  │  ├─ weights.pt
│  │  ├─ Object_Detection_RTDetr_101/
│  │  │  ├─ weights.pt
│  ├─ instance_segmentation/
```

The URL where to download the weights of a given architecture is specified in the respective model manifest.
The manifest themselves are stored in the filesystem too, under the `model_manifests` folder, and grouped by task type:

```
BASE_DATA_DIR/
├─ model_manifests/
│  ├─ classification/
│  │  ├─ efficientnet_b0.yaml
│  ├─ detection/
│  │  ├─ yolox_s.yaml
│  │  ├─ rtdetr_101.yaml
│  ├─ instance_segmentation/
│  │  ├─ mask_rcnn_r50_v1.yaml
```

## Training and evaluation

Training a model is a complex, multi-step process, and as such, it is represented by a job in Geti.
A job is an instance of a structured workflow that performs a specific function (in this case, training a model).
It runs in the background when resources are available, and eventually finishes after a potentially long but
finite amount of time; for details about how jobs are scheduled and executed, see [Jobs](jobs.md).

The first step of the training job is the preparation of the dataset. In fact, the dataset items as well as their
annotations already exist within the database, but in a layout designed for transactional workloads, like an API
that returns or modifies individual items. On the other hand, training needs to read items in batches and repeatedly
(every epoch), so the dataset must be converted into a format optimized for this kind of access pattern.
For this purpose, the training job creates a [Datumaro](https://github.com/open-edge-platform/datumaro) `Dataset` and
populates it with the samples from the database.
During the conversion, a subset is assigned to any item that doesn't already have one; the assignment is based on
stratified sampling, and each item's subset remains unchanged in subsequent training rounds to avoid subset leakage.

The data used for training can be scoped in three ways:

- the entire dataset, in its most recent state (the default);
- a [dataset view](dataset.md#dataset-views), by passing `dataset_view_id` in the job parameters, so that only the
  media assigned to that view is used, and subsets are assigned within the view;
- an existing [dataset revision](dataset.md#dataset-revisions), by passing `dataset_revision_id`, to train on the
  exact same data as another model.

The last two parameters are mutually exclusive. In the first two cases, the job creates a new dataset revision unless
an up-to-date one already exists for the same scope.

In advanced training settings, **Number of workers** controls data-loading subprocesses for training and validation.
It defaults to `2`; set it to `0` to load data in the main process. Testing uses `1` worker from the model recipe and
is not changed by this setting. Existing saved training configurations keep their configured worker count.

The actual training loop is controlled by the OTX `Engine`, configured with an `OTXDataModule` that is initialized
from the previously created `Dataset`. Just before the loop starts, the hyperparameters are serialized to a YAML file
in OTX-compatible format, and any necessary base weights are downloaded if not already cached locally.
Training is a lengthy process that involves multiple epochs of forward and backward passes, optimization steps,
and periodic evaluation on the validation set. All these operations are handled internally by OTX, which works
seamlessly with different devices including CPU and GPUs (Intel and Nvidia).
Throughout the training, various metrics (e.g. accuracy and loss) are logged to a JSON file for later analysis.
After training, the resulting PyTorch weights are converted to OpenVINO IR format using the
[OpenVINO model converter](https://docs.openvino.ai/2024/notebooks/convert-to-openvino-with-output.html).
Finally, the training job updates the model revision record in the database with the training status, timestamps,
and other relevant metadata.

The final step is the evaluation of the trained model on the testing subset, with all the metrics supported by the
specific task (e.g. mAP for object detection, see [Evaluation Metrics](#evaluation-metrics) for the complete list).
The results are stored in the `evaluations` table in the database, linked to the corresponding model revision.
The metrics help users assess the model's performance and decide whether to enable it in the inference
pipeline. Implementation-wise, the evaluation step relies on ModelAPI to generate the predictions which are then
compared to the ground truth annotations to compute the metrics.

![Training data flow](media/training-data-flow.jpg)

> [!NOTE]
> For training purposes, the Datumaro `Dataset` can be kept in-memory and consumed as is by OTX.
> However, persisting it to disk is still necessary if, at a later time, the user wants to re-train another model
> on the same dataset revision, or to simply inspect the dataset contents. For this reason, it is recommended to
> store the dataset in a format like Parquet that allows efficient loading and querying, with or without Datumaro.

### Tiling

Models that support tiling (detection and instance segmentation) can be trained on tiles of large images, enabled in
automatic or custom mode in the advanced training settings. **Object visibility threshold in tile** sets how much of an
object's bounding box or polygon area must be visible inside a tile for the object to be included, in its visible
(cut) extent, on that tile:

- `0.5` (default): include an object only if at least half of it is visible;
- `0`: include every object that intersects the tile, however little is visible;
- `1`: include only objects that are fully inside the tile.

The setting applies to the objects of training and validation tiles. Objects that are large compared to the tile
size can be left out of every tile when no tile contains the required fraction, so choose the tile size and the
threshold according to the size of the objects in the dataset.

Before this setting existed, bounding boxes were kept on any intersection while polygons already used `0.5`. Training
configurations saved earlier use the `0.5` default; models that are already trained are not affected.

In automatic mode the tile parameters are computed from the training annotations: the overlap is set to `0.25` and the
tile size is derived from the larger edge of the objects so that about 95% of the objects are fully visible in at least
one tile. When the typical object is already large enough in the model input after the whole-image resize to the model
input size, tiling brings no benefit and is switched off for that dataset; the object visibility threshold above then
applies to the full images as usual.

Two more settings are available in both automatic and custom mode:

- **Tile merge overlap (IoU)** (`tile_iou_threshold`, default `0.45`): decides when two predictions from neighboring
  tiles count as the same object and are merged. IoU (intersection over union) measures how much two boxes overlap,
  from 0 to 1. The default works for most datasets. Lower it if the same object is detected twice along tile borders.
  Raise it if two close objects of the same class get merged into one. This is not the tile overlap setting, which
  controls how much the tiles overlap each other. It is used when the model is evaluated and when it makes predictions.
- **Include full-image pass** (`tile_with_full_img`, default off): also runs the model on the whole image, shrunk to the
  model input size, in addition to the tiles. Turn it on if your images contain large objects that a tile cuts apart.
  Leave it off if all your objects are small. It makes training and inference slower, and on the shrunk image small
  objects can be missed and false detections can rise. For instance and semantic segmentation, evaluating the
  full-image pass on very large images needs much more memory, because the model returns its masks at the full image
  size (for semantic segmentation, one map per class).

A model trained with tiling is also run with tiling in the application, both for predictions in the annotation view and
in the live pipeline, with the tile size, overlap, tile merge overlap (IoU) and full-image pass setting it was trained with. A
tiled prediction takes about as many model runs as there are tiles, so it is much slower than a prediction on the whole
image: on CPU, one 5472x3648 image with 400 px tiles and a `0.25` overlap took about 24 seconds. Models exported
before these settings existed keep running without the full-image pass. In the live pipeline, a tiled model processes
one frame at a time, so the frame rate drops accordingly.

#### Detect small objects with tiling

Try tiling when objects become hard to see after the whole image is resized to the model's input size. For example,
small components on a circuit board can retain more detail when the model sees a tile of the board.

1. Create an **Object detection** project. Use representative images at their original resolution and annotate the
   small objects with bounding boxes. If you already have labels, [import the annotated dataset](dataset-ie.md).
2. Open **Train model**, choose an architecture, and select **Default pre-trained weights**. In **Advanced settings**,
   open **Data management**, expand **Tiling**, and select **Off**. Train this revision as your baseline.
3. Open **Train model** again. Select the baseline's dataset revision under **Select dataset** to use the same images,
   annotations, and splits. Keep the architecture, input weights, and other training settings the same. Set **Tiling**
   to **Automatic** and train a second revision.
4. Compare the revisions on the same test subset. Check [evaluation metrics](#evaluation-metrics) and inspect
   predictions on images with the smallest objects. Look for missed objects and repeated boxes along tile boundaries.
5. If you still miss small objects, try **Custom** with a smaller tile size and enough tile overlap to keep objects
   near boundaries visible in at least one tile. Use **Tile merge overlap (IoU)** to tune duplicate suppression.
   Compare again before choosing a revision.

Run the selected revision in the [inference pipeline](pipeline.md#models) and check its frame rate on a representative
source. Tiling can improve detection of small objects, and the extra model runs per frame increase inference time.

### Evaluation metrics

The following table lists the evaluation metrics supported by Geti for each task type.
Most of the metrics commonly used in research and industry are included.

| Task Type                 | Metrics                                                   |
| ------------------------- | --------------------------------------------------------- |
| Multiclass Classification | Accuracy, Precision, Recall, F1                           |
| Multilabel Classification | Subset Accuracy, Hamming Loss, Precision, Recall, F1, mAP |
| Object Detection          | mAP@0.5-0.95 (and single mAP at the various thresholds)   |
| Instance Segmentation     | mAP@0.5-0.95 (and single mAP at the various thresholds)   |

## Model deletion

Model artifacts, especially the weights, can consume a significant amount of disk space.
To manage storage effectively, Geti allows users to delete model revisions or just their weights when they
are no longer needed. Deleting a model revision removes its metadata from the database and all associated files
from the filesystem, while deleting just the weights retains the metadata for tracking purposes but frees up
the disk space used by the weight files.
After removing the weights, it is no longer possible to use the model for inference or as a base for further training.
In any case, the deletion of a model has no impact on the other models in the project, even if they were fine-tuned
from the deleted model (in this case, the parent link is deleted too).

## Model caching in the inference server

Loading a model into the inference server is expensive: the OpenVINO IR files must be read from disk and compiled
for the target device. To avoid paying that cost on every request, the inference server keeps a small cache of
loaded models, so that switching back and forth between models (for example, when comparing predictions of two
models on the same media) does not trigger a reload every time.

The cache holds at most `INFERENCE_MAX_MODELS` models at the same time (2 by default). Entries are keyed by model
variant, and a model is evicted from the cache when:

- **The cache is full** and room is needed for another model. The least recently used model is evicted first.
  A model that is currently serving an inference request is never evicted; if all the entries are busy, the new
  request waits, and eventually fails if no slot frees up in time.
- **The model has been idle** for longer than `INFERENCE_MODEL_TTL` seconds (120 by default). The time-to-live is
  tracked per model, and a background monitor unloads every model whose TTL has expired.
- **The same model is requested on a different device**. A model is loaded for one device only, so switching device
  (for example, from CPU to GPU) unloads the model and loads it again on the new device.

| Environment variable     | Default | Description                                                                        |
| ------------------------ | ------- | ---------------------------------------------------------------------------------- |
| `INFERENCE_MAX_MODELS`   | `2`     | Maximum number of models kept loaded at the same time.                             |
| `INFERENCE_MODEL_TTL`    | `120`   | Seconds a model may stay idle in the cache before it is unloaded.                  |
| `INFERENCE_LOCK_TIMEOUT` | `120`   | Seconds a request waits for a model busy with another inference before timing out. |

Inference on different models runs in parallel, while concurrent requests for the same model are serialized, since
the underlying ModelAPI objects are not safe for concurrent use. Concurrent requests for a model that is not cached
yet share a single load, rather than loading the same model several times.

## API

See the [API reference](api.md#models).
