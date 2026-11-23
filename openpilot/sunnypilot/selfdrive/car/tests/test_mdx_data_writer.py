import os
import tempfile
import unittest

from openpilot.sunnypilot.selfdrive.car.mdx_data_writer import CsvSampleWriter

HEADER = "frame,v_mps,road_load_mps2"


class TestMdxDataWriter(unittest.TestCase):
  def test_writes_header_and_rows(self):
    with tempfile.TemporaryDirectory() as d:
      w = CsvSampleWriter(HEADER, "coast", directory=d, start_thread=False)
      for i in range(5):
        w.add((i, 20.0, 0.45))
      self.assertEqual(w.process(), 5)
      files = os.listdir(d)
      self.assertEqual(len(files), 1)
      with open(os.path.join(d, files[0]), encoding="utf-8") as f:
        lines = f.read().splitlines()
      self.assertEqual(lines[0], "unix_time," + HEADER)
      self.assertEqual(len(lines), 6)
      self.assertTrue(lines[1].endswith(",0,20.0,0.45"))
      w._close()

  def test_rotates_files_and_caps_total(self):
    with tempfile.TemporaryDirectory() as d:
      # old files from earlier drives
      for n in range(5):
        p = os.path.join(d, f"coast_2000010{n}-000000.csv")
        with open(p, "w", encoding="utf-8") as f:
          f.write("x" * 4000)
        os.utime(p, (1_000_000_000 + n, 1_000_000_000 + n))  # old mtimes, oldest first
      w = CsvSampleWriter(HEADER, "coast", directory=d, max_total_bytes=12000, max_file_bytes=3000, start_thread=False)
      for i in range(400):
        w.add((i, 25.0, 0.5))
        if i % 50 == 0:
          w.process()
      w.process()
      w._close()
      files = sorted(os.listdir(d))
      new_files = [f for f in files if not f.startswith("coast_2000")]
      self.assertGreater(len(new_files), 1, "should have rotated to a new file")
      total = sum(os.path.getsize(os.path.join(d, f)) for f in files)
      self.assertLessEqual(total, 12000 + 3500)  # cap enforced when each new file opens
      self.assertNotIn("coast_20000100-000000.csv", files, "oldest file should be deleted first")

  def test_streams_have_separate_budgets(self):
    with tempfile.TemporaryDirectory() as d:
      other = os.path.join(d, "accel_20000101-000000.csv")
      with open(other, "w", encoding="utf-8") as f:
        f.write("x" * 50000)
      w = CsvSampleWriter(HEADER, "coast", directory=d, max_total_bytes=1000, start_thread=False)
      w.add((0, 1.0, 0.1))
      w.process()
      w._close()
      self.assertTrue(os.path.exists(other), "coast budget must not delete accel files")
      self.assertTrue(any(f.startswith("coast_") for f in os.listdir(d)))

  def test_full_queue_drops_instead_of_blocking(self):
    with tempfile.TemporaryDirectory() as d:
      w = CsvSampleWriter(HEADER, "coast", directory=d, start_thread=False)
      for i in range(w.queue.maxsize + 10):
        w.add((i, 1.0, 0.1))
      self.assertEqual(w.dropped, 10)


if __name__ == "__main__":
  unittest.main()
