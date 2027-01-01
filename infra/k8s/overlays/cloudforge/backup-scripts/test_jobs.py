#!/usr/bin/env python3
"""Exercise job scripts with fake MongoDB and S3 commands, without a cluster."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time
import unittest
import uuid

SCRIPTS = Path(__file__).resolve().parent
MOCK = r'''#!/usr/bin/env python3
import json, os, pathlib, sys
import time
from urllib.parse import unquote
name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
work = pathlib.Path(os.environ["WORK_DIR"])
tenants = json.loads(os.environ["TEST_TENANTS_JSON"]) if os.environ.get("TEST_TENANTS_JSON") else os.environ.get("TEST_TENANTS", "vv_a,vv_b,vv_c").split(",")
if name == "mc":
    if args[0] == "alias":
        if os.environ.get("SLOW_ALIAS"):
            time.sleep(1)
        sys.exit(int(os.environ.get("FAIL_ALIAS", "0")))
    if args[0] == "find":
        db = args[1].rstrip("/").split("/")[-1]
        if db != os.environ.get("MISSING_DB"):
            print(f"backup-target/bucket/{db}/20260101-000000.archive.gz")
    elif args[0] == "cp":
        src, dst = args[1:]
        if "/monitoring/" in dst:
            if os.environ.get("FAIL_REPORT"):
                sys.exit(1)
            (work / "uploaded.json").write_text(pathlib.Path(src).read_text())
            (work / "uploaded-key").write_text(dst)
        elif dst.startswith("backup-target/"):
            if os.environ.get("FAIL_UPLOAD") and os.environ["FAIL_UPLOAD"] in dst:
                sys.exit(1)
        else:
            pathlib.Path(dst).write_bytes(b"archive")
elif name == "mongodump":
    uri = next(a for a in args if a.startswith("--uri="))
    archive = next(a.split("=", 1)[1] for a in args if a.startswith("--archive="))
    db = unquote(uri.split("/")[-1].split("?")[0])
    pathlib.Path(archive).write_bytes(db.encode())
elif name == "mongorestore":
    if os.environ.get("FAIL_RESTORE"):
        sys.exit(1)
elif name == "mongod":
    time.sleep(60)
elif name == "mongosh":
    expr = args[-1]
    if "ping" in expr:
        print("1")
    elif 'getCollection("tenants")' in expr:
        if os.environ.get("FAIL_DISCOVERY"):
            sys.exit(1)
        print("\n".join(filter(None, tenants)))
    elif "listDatabases" in expr:
        print("\n".join(filter(None, tenants)))
    elif "db.stats()" in expr:
        db = unquote(args[0].split("/")[-1].split("?")[0])
        print(0 if os.environ.get("ZERO_COUNTS") else (tenants.index(db) + 1) * 100)
    elif "dropDatabase()" in expr:
        target = json.loads(expr.split("getSiblingDB(", 1)[1].split(").dropDatabase()", 1)[0])
        if target not in tenants:
            sys.exit(1)
    elif "countDocuments" in expr:
        restored = "getSiblingDB" in expr
        failure = os.environ.get("FAIL_RESTORED_COUNT" if restored else "FAIL_SOURCE_COUNT")
        if failure == "after_output":
            print("3")
            sys.exit(1)
        if failure == "invalid":
            print("not-a-number")
            sys.exit(0)
        if failure == "empty":
            sys.exit(1)
        print(0 if os.environ.get("ZERO_COUNTS") else 4 if restored and os.environ.get("MISMATCH") else 3)
'''


class JobTest(unittest.TestCase):
    def setUp(self):
        self.work = SCRIPTS / (".test-work-" + uuid.uuid4().hex)
        self.work.mkdir()
        self.bin = self.work / "bin"
        self.bin.mkdir()
        for name in ("mc", "mongosh", "mongodump", "mongorestore", "mongod"):
            path = self.bin / name
            path.write_text(MOCK)
            path.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}",
                        SCRIPT_DIR=str(SCRIPTS), WORK_DIR=str(self.work),
                        JOB_NAME="mongodb-backup-123", POD_NAME="pod-1",
                        MONGODB_HOST="mongodb:27017", REGISTRY_DB_NAME="vinylvault_registry",
                        MONGODB_ROOT_USERNAME="user", MONGODB_ROOT_PASSWORD="secret",
                        S3_ENDPOINT="https://example.invalid", AWS_ACCESS_KEY_ID="key",
                        AWS_SECRET_ACCESS_KEY="secret", BUCKET_NAME="bucket")

    def tearDown(self):
        shutil.rmtree(self.work)

    def run_job(self, kind, **settings):
        env = dict(self.env, **settings)
        result = subprocess.run(["bash", str(SCRIPTS / f"{kind}.sh")],
                                env=env, text=True, capture_output=True, timeout=20)
        report_path = self.work / "uploaded.json"
        report = json.loads(report_path.read_text()) if report_path.exists() else None
        return result, report

    def start_sidecar(self):
        process = subprocess.Popen(["bash", str(SCRIPTS / "sidecar.sh")],
                                   env=self.env, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop_sidecar, process)
        time.sleep(0.1)
        self.assertIsNone(process.poll(), "sidecar did not start")
        return process

    @staticmethod
    def stop_sidecar(process):
        if process.poll() is None:
            process.terminate()
        process.communicate(timeout=10)

    def test_backup_complete_compressed_sum_and_attempt_key(self):
        result, report = self.run_job("backup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["status"], "success")
        self.assertEqual(report["total_bytes"], sum(map(len, ("vinylvault_registry", "vv_a", "vv_b", "vv_c"))))
        self.assertEqual(report["tenants"], [])
        self.assertTrue((self.work / "uploaded-key").read_text().endswith("/backup/mongodb-backup-123/pod-1.json"))

    def test_backup_partial_and_reporting_failure(self):
        result, report = self.run_job("backup", FAIL_UPLOAD="vv_b")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((report["status"], report["error"], report["total_bytes"]), ("failure", "job_failed", None))
        (self.work / "uploaded.json").unlink()
        result, report = self.run_job("backup", FAIL_REPORT="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(report)

    def test_legacy_valid_tenant_names_with_uri_and_wildcard_characters(self):
        names = ["vv_a+Legacy", "vv_b?quote'*,中"]
        settings = {"TEST_TENANTS_JSON": json.dumps(names, ensure_ascii=False)}
        result, report = self.run_job("backup", **settings)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["total_bytes"], sum(len(x.encode()) for x in ["vinylvault_registry", *names]))
        result, report = self.run_job("restore", **settings)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([x["name"] for x in report["tenants"]], names)
        self.assertTrue(all(x["status"] == "success" for x in report["tenants"]))
        self.assertEqual(report["tenants"][1]["archive"], names[1] + "/20260101-000000.archive.gz")

    def test_invalid_database_name_does_not_produce_success(self):
        result, report = self.run_job("backup", TEST_TENANTS="vv_a.invalid")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report["status"], "failure")

    def test_discovery_failure_cannot_be_a_successful_registry_only_backup(self):
        result, report = self.run_job("backup", FAIL_DISCOVERY="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report["status"], "failure")
        self.assertIsNone(report["total_bytes"])

    def test_restore_one_tenant_and_counts(self):
        result, report = self.run_job("restore", TEST_TENANTS="vv_a")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.work / "verification-complete").exists())
        self.assertEqual(len(report["tenants"]), 1)
        tenant = report["tenants"][0]
        self.assertEqual((tenant["name"], tenant["tier"], tenant["logical_bytes"]), ("vv_a", "small", 100))
        self.assertEqual((tenant["archive"], tenant["archive_bytes"]), ("vv_a/20260101-000000.archive.gz", 7))
        self.assertEqual((tenant["source_count"], tenant["restored_count"], tenant["status"]), (3, 3, "success"))
        self.assertIsNone(report["total_bytes"])

    def test_restore_two_tenants_deduplicates_tiers(self):
        result, report = self.run_job("restore", TEST_TENANTS="vv_a,vv_b")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([(t["name"], t["tier"]) for t in report["tenants"]],
                         [("vv_a", "small"), ("vv_b", "medium")])

    def test_restore_records_real_zero_counts(self):
        result, report = self.run_job("restore", TEST_TENANTS="vv_a", ZERO_COUNTS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        tenant = report["tenants"][0]
        self.assertEqual((tenant["logical_bytes"], tenant["source_count"], tenant["restored_count"]), (0, 0, 0))

    def test_failed_count_queries_preserve_valid_partial_report(self):
        for field in ("SOURCE", "RESTORED"):
            for failure in ("empty", "invalid", "after_output"):
                with self.subTest(field=field, failure=failure):
                    result, report = self.run_job(
                        "restore", TEST_TENANTS="vv_a", **{f"FAIL_{field}_COUNT": failure}
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(report["status"], "failure")
                    tenant = report["tenants"][0]
                    self.assertEqual((tenant["name"], tenant["status"], tenant["archive_bytes"]),
                                     ("vv_a", "failure", 7))
                    self.assertEqual(tenant["source_count"], None if field == "SOURCE" else 3)
                    self.assertIsNone(tenant["restored_count"])
                    self.assertTrue((self.work / "verification-complete").exists())

    def test_restore_missing_and_mismatch_preserve_partial_details(self):
        result, report = self.run_job("restore", MISSING_DB="vv_b", MISMATCH="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual([x["error"] for x in report["tenants"]], ["count_mismatch", "missing_archive", "count_mismatch"])
        self.assertIsNone(report["tenants"][1]["archive_bytes"])
        self.assertIsNone(report["tenants"][1]["source_count"])
        self.assertTrue((self.work / "verification-complete").exists())

    def test_early_failure_and_restore_failure_signal_sidecar(self):
        result, report = self.run_job("restore", FAIL_ALIAS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(report)
        self.assertTrue((self.work / "verification-complete").exists())
        result, report = self.run_job("restore", FAIL_RESTORE="1")
        self.assertNotEqual(result.returncode, 0)
        tenant = report["tenants"][0]
        self.assertEqual(tenant["error"], "job_failed")
        self.assertEqual(tenant["archive_bytes"], 7)
        self.assertIsNone(tenant["source_count"])

    def test_missing_common_script_still_signals_sidecar(self):
        result, report = self.run_job("restore", SCRIPT_DIR=str(self.work))
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(report)
        self.assertTrue((self.work / "verification-complete").exists())

    def test_report_upload_failure_signals_sidecar_and_fails_restore(self):
        sidecar = self.start_sidecar()
        result, report = self.run_job("restore", FAIL_REPORT="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(report)
        self.assertTrue((self.work / "verification-complete").exists())
        sidecar.communicate(timeout=10)
        self.assertEqual(sidecar.returncode, 0)

    def test_local_report_write_failure_signals_sidecar_and_fails_restore(self):
        sidecar = self.start_sidecar()
        (self.work / "report-pod-1.json").mkdir()
        result, report = self.run_job("restore", TEST_TENANTS="vv_a")
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(report)
        self.assertTrue((self.work / "verification-complete").exists())
        sidecar.communicate(timeout=10)
        self.assertEqual(sidecar.returncode, 0)

    def test_retry_uses_distinct_pod_report_key(self):
        result, _ = self.run_job("backup", POD_NAME="retry-pod")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.work / "uploaded-key").read_text().endswith("/retry-pod.json"))

    def test_term_during_setup_still_signals_sidecar_and_reports_failure(self):
        sidecar = self.start_sidecar()
        process = subprocess.Popen(["bash", str(SCRIPTS / "restore.sh")],
                                   env=dict(self.env, SLOW_ALIAS="1"),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        time.sleep(0.3)
        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=10)
        self.assertNotEqual(process.returncode, 0)
        self.assertTrue((self.work / "verification-complete").exists())
        report = json.loads((self.work / "uploaded.json").read_text())
        self.assertEqual((report["status"], report["error"]), ("failure", "job_failed"))
        sidecar.communicate(timeout=10)
        self.assertEqual(sidecar.returncode, 0)


if __name__ == "__main__":
    unittest.main()
