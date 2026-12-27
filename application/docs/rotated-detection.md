# Rotated detection with instance segmentation

Train an instance segmentation model for objects that can appear at different angles, such as parts on a conveyor.
After inference, fit a minimum-area rectangle to each predicted mask.

## Train and download the model

1. Create an **Instance segmentation** project in Geti. Draw a separate polygon around each object and assign its label.
2. In **Models**, train a Mask R-CNN model with tiling disabled. Check the predicted masks on held-out images with
   objects at different angles. See [Model management](models.md) for the model lifecycle.
3. Open the trained model's **OpenVINO** variants and download one. Extract the archive and keep `model.xml` and
   `model.bin` together.

## Draw rotated rectangles

Save the following as `rotated_detection.py` in the extracted directory. Set `image_path` to an image you want to
inspect. The archive includes a sample image when one is available.

```python
import cv2
import numpy as np
from model_api.models import Model, add_rotated_rects


def main():
    image_path = "image.jpg"
    image = cv2.imread(image_path)
    if image is None:
        raise OSError(f"Could not read {image_path}")

    model = Model.create_model("model.xml", device="CPU", configuration={"postprocess_semantic_masks": True})
    result = add_rotated_rects(model(image))

    for label, score, rect in zip(result.labels, result.scores, result.rotated_rects, strict=True):
        _, (width, height), _ = rect
        if width <= 0 or height <= 0:
            continue

        corners = np.rint(cv2.boxPoints(rect)).astype(np.int32)
        cv2.polylines(image, [corners], isClosed=True, color=(0, 255, 0), thickness=2)
        print(label, f"{score:.2f}", corners.tolist())

    output_path = "rotated-detections.png"
    if not cv2.imwrite(output_path, image):
        raise OSError(f"Could not write {output_path}")


if __name__ == "__main__":
    main()
```

Run the script from the extracted directory. `uv` uses the archive's `pyproject.toml` to install the dependencies.

```sh
uv run rotated_detection.py
```

The script prints the model's label ID, confidence, and four rectangle corners for each detection with a usable mask.
The corner coordinates are in input-image pixels. Open `rotated-detections.png` to check the result against the objects
in the image.
