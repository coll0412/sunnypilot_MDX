#!/usr/bin/env python3
"""
openpilot side of the serial steering MDX longitudinal modes (opendbc/sunnypilot/car/honda/nidec_long).

- The mode param "HondaNidecLongMode" reaches opendbc through sunnypilot's car-specific params list
  (sunnypilot/selfdrive/car/interfaces.py initialize_params -> opendbc sunnypilot setup_interfaces).
- setup_honda_nidec_long_store() gives the car controller a store backed by the "HondaNidecLongState" param, written
  in a background thread so the car process never blocks on disk.

Command line (on the device, from /data/openpilot):
  python3 -m openpilot.sunnypilot.selfdrive.car.honda_nidec_long show            # mode + learned values
  python3 -m openpilot.sunnypilot.selfdrive.car.honda_nidec_long mode 2          # 0 stock, 1 mapped, 2 adaptive
  python3 -m openpilot.sunnypilot.selfdrive.car.honda_nidec_long export FILE     # save learned values to a JSON file
  python3 -m openpilot.sunnypilot.selfdrive.car.honda_nidec_long import FILE     # load them back (e.g. fresh install)
  python3 -m openpilot.sunnypilot.selfdrive.car.honda_nidec_long reset           # forget learned values
  python3 -m openpilot.sunnypilot.selfdrive.car.honda_nidec_long data            # data collected so far
  python3 -m openpilot.sunnypilot.selfdrive.car.honda_nidec_long collect off     # stop data collection (or: on)
Data collection (any mode, on by default) writes /data/media/0/mdx_data/coast_*.csv (coasting samples, 100 Hz) and
accel_*.csv (command vs response while engaged, 10 Hz); 100 MB per stream, oldest files deleted first.
The exported file can also be committed as opendbc/sunnypilot/car/honda/nidec_long/learned_seed.json, which is used
whenever the device has no stored values. Mode/import/reset take effect the next time the car starts (go offroad).
"""
import glob
import json
import os
import sys
import threading
from queue import Empty, Queue

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.selfdrive.car.mdx_data_writer import (COLLECT_OFF_FLAG, DATA_DIR, STREAMS, CsvSampleWriter,
                                                               collection_enabled)

MODE_KEY = "HondaNidecLongMode"
STATE_KEY = "HondaNidecLongState"


class ParamsNidecLongStore:
  def __init__(self, params: Params | None = None):
    self.params = params or Params()
    self._queue: Queue = Queue()
    self._thread = threading.Thread(target=self._run, name="honda-nidec-long-store", daemon=True)
    self._thread.start()

  def load(self) -> dict | None:
    try:
      value = self.params.get(STATE_KEY)
      return value if isinstance(value, dict) else None
    except Exception:
      cloudlog.exception("honda_nidec_long: failed to read learned state")
      return None

  def save(self, record: dict) -> None:
    self._queue.put(record)  # non-blocking for the car process

  def _run(self) -> None:
    while True:
      record = self._queue.get()
      try:
        while True:  # only the newest snapshot matters
          record = self._queue.get_nowait()
      except Empty:
        pass
      try:
        self.params.put(STATE_KEY, record)
      except Exception:
        cloudlog.exception("honda_nidec_long: failed to write learned state")


def setup_honda_nidec_long_store(CI, params: Params | None = None) -> None:
  CC = getattr(CI, "CC", None)
  if CC is None or not hasattr(CC, "nidec_long_store"):
    return
  CC.nidec_long_store = ParamsNidecLongStore(params)

  # data collection: rolling CSVs in /data/media/0/mdx_data; when off the car controller skips the loggers entirely
  if not collection_enabled():
    cloudlog.info("honda_nidec_long: data collection off")
    return
  try:
    from opendbc.sunnypilot.car.honda.nidec_long import accel_logger, coast_logger
    for attr, prefix, header in (("coast_detector", "coast", coast_logger.CSV_HEADER),
                                 ("accel_logger", "accel", accel_logger.CSV_HEADER)):
      logger = getattr(CC, attr, None)
      if logger is not None:
        logger.sink = CsvSampleWriter(header, prefix)
  except Exception:
    cloudlog.exception("honda_nidec_long: data collection disabled")


def _main(argv: list[str]) -> int:
  params = Params()
  cmd = argv[1] if len(argv) > 1 else "show"
  if cmd == "show":
    print("mode:", params.get(MODE_KEY, return_default=True), "(0 stock, 1 mapped, 2 adaptive)")
    print(json.dumps(params.get(STATE_KEY), indent=2))
  elif cmd == "mode" and len(argv) > 2:
    params.put(MODE_KEY, int(argv[2]))
    print("mode set to", int(argv[2]), "- applies the next time the car starts")
  elif cmd == "export" and len(argv) > 2:
    state = params.get(STATE_KEY)
    if not isinstance(state, dict):
      print("no learned values stored yet")
      return 1
    with open(argv[2], "w", encoding="utf-8") as f:
      json.dump(state, f, indent=2)
    print("exported to", argv[2])
  elif cmd == "import" and len(argv) > 2:
    with open(argv[2], encoding="utf-8") as f:
      state = json.load(f)
    if not (isinstance(state, dict) and isinstance(state.get("values"), dict)):
      print("not a learned-values file")
      return 1
    params.put(STATE_KEY, state)
    print("imported", len(state["values"]), "values - applies the next time the car starts")
  elif cmd == "reset":
    params.remove(STATE_KEY)
    print("learned values cleared")
  elif cmd == "data":
    print("collection:", "on" if collection_enabled() else "off", "-", DATA_DIR)
    for prefix in STREAMS:
      files = sorted(glob.glob(os.path.join(DATA_DIR, f"{prefix}_*.csv")))
      total = sum(os.path.getsize(f) for f in files)
      rows = 0
      for fn in files:
        with open(fn, encoding="utf-8") as f:
          rows += max(0, sum(1 for _ in f) - 1)
      rate = 100 if prefix == "coast" else 10
      print(f"  {prefix}: {len(files)} files, {total / 1e6:.1f} MB, {rows} samples (~{rows / rate / 60:.1f} min)")
  elif cmd == "collect" and len(argv) > 2 and argv[2] in ("on", "off"):
    if argv[2] == "off":
      open(COLLECT_OFF_FLAG, "w").close()
    elif os.path.exists(COLLECT_OFF_FLAG):
      os.remove(COLLECT_OFF_FLAG)
    print("data collection", argv[2], "- applies the next time the car starts (existing files are kept)")
  else:
    print(__doc__)
    return 1
  return 0


if __name__ == "__main__":
  sys.exit(_main(sys.argv))
