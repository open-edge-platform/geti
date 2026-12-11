# getitrack

Multi-object tracking toolkit.

getitrack turns per frame detections into stable object tracks. It is detector agnostic: bring bounding boxes from any detection framework and get track ids back.

## Installation

Requires Python 3.11.5 through 3.14.

<!-- prettier-ignore -->
> [!NOTE]
> `getitrack` is not yet available through PyPI.

```bash
pip install -e .
```

For development:

```bash
just venv
```

## Development

```bash
just lint        # ruff + pyrefly
just test-unit   # pytest
```

## License

Apache License 2.0. See [LICENSE](../../LICENSE) for details.
