"""
Rolling CSV writer for MDX coast-down samples (opendbc/sunnypilot/car/honda/nidec_long/coast_logger.py).

- One file per drive (and a new one every MAX_FILE_BYTES): coast_<YYYYmmdd-HHMMSS>[_n].csv in COAST_DIR
- When the folder exceeds MAX_TOTAL_BYTES, the oldest files are deleted
- All disk I/O happens in a background thread; add() never blocks the car process. If the queue backs up
  (stuck disk), samples are dropped rather than growing memory.

Copy the folder to a PC and analyze with mdx-port/tools/mdx_coastdown.py "<folder>/*.csv".
Pure python (no openpilot imports) so it can be tested anywhere.
"""
import os
import queue
import threading
import time

COAST_DIR = "/data/media/0/mdx_coast"
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_QUEUE = 20000  # ~3 min of samples at 100 Hz
FLUSH_S = 5.0


class CoastSampleWriter:
  def __init__(self, header: str, directory: str = COAST_DIR, max_total_bytes: int = MAX_TOTAL_BYTES,
               max_file_bytes: int = MAX_FILE_BYTES, start_thread: bool = True):
    self.header = header
    self.directory = directory
    self.max_total_bytes = max_total_bytes
    self.max_file_bytes = max_file_bytes
    self.queue: queue.Queue = queue.Queue(maxsize=MAX_QUEUE)
    self.dropped = 0
    self._file = None
    self._file_bytes = 0
    self._part = 0
    self._stamp = time.strftime("%Y%m%d-%H%M%S")
    if start_thread:
      threading.Thread(target=self._run, name="mdx-coast-writer", daemon=True).start()

  def add(self, row: tuple) -> None:
    try:
      self.queue.put_nowait((time.time(), row))  # noqa: TID251  wall clock on purpose: lines up with drive logs
    except queue.Full:
      self.dropped += 1

  # ---- background thread ----
  def _run(self) -> None:
    while True:
      self.process(block=True)

  def process(self, block: bool = False) -> int:
    """Write everything queued; returns the number of rows written. Used by the thread and by tests."""
    rows = []
    try:
      rows.append(self.queue.get(timeout=FLUSH_S) if block else self.queue.get_nowait())
      while True:
        rows.append(self.queue.get_nowait())
    except queue.Empty:
      pass
    if not rows:
      return 0
    try:
      self._write(rows)
    except OSError:
      self.dropped += len(rows)
      self._close()
    return len(rows)

  def _open(self) -> None:
    os.makedirs(self.directory, exist_ok=True)
    suffix = f"_{self._part}" if self._part else ""
    path = os.path.join(self.directory, f"coast_{self._stamp}{suffix}.csv")
    self._file = open(path, "a", encoding="utf-8")  # kept open across writes
    self._file_bytes = self._file.tell()
    if self._file_bytes == 0:
      self._file.write("unix_time," + self.header + "\n")
    self._enforce_total_limit()

  def _close(self) -> None:
    if self._file is not None:
      try:
        self._file.close()
      except OSError:
        pass
      self._file = None

  def _write(self, rows) -> None:
    if self._file is None:
      self._open()
    text = "".join(f"{t:.2f}," + ",".join(str(x) for x in row) + "\n" for t, row in rows)
    self._file.write(text)
    self._file.flush()
    self._file_bytes += len(text)
    if self._file_bytes >= self.max_file_bytes:
      self._close()
      self._part += 1

  def _enforce_total_limit(self) -> None:
    files = sorted((os.path.join(self.directory, f) for f in os.listdir(self.directory) if f.startswith("coast_") and f.endswith(".csv")),
                   key=os.path.getmtime)
    total = sum(os.path.getsize(f) for f in files)
    current = self._file.name if self._file is not None else None
    for f in files:
      if total <= self.max_total_bytes:
        break
      if f == current:
        continue
      size = os.path.getsize(f)
      os.remove(f)
      total -= size
