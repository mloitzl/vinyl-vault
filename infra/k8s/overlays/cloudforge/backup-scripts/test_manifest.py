#!/usr/bin/env python3
"""Verify Job labels and script wiring in the rendered cloudforge overlay."""
from pathlib import Path
import subprocess
import unittest

import yaml

OVERLAY = Path(__file__).resolve().parent.parent


class ManifestTest(unittest.TestCase):
    def test_instrumented_jobs_have_schema_label_and_script_mounts(self):
        rendered = subprocess.run(["kubectl", "kustomize", str(OVERLAY)], check=True,
                                  text=True, capture_output=True).stdout
        resources = [resource for resource in yaml.safe_load_all(rendered) if resource]
        jobs = {resource["metadata"]["name"]: resource for resource in resources
                if resource["kind"] == "CronJob"}
        self.assertEqual(set(jobs), {"mongodb-backup", "mongodb-backup-verify"})
        for name, resource in jobs.items():
            spec = resource["spec"]["jobTemplate"]
            self.assertEqual(spec["metadata"]["labels"]["vinylvault.cloudforge.cc/report-schema"], "v1")
            pod = spec["spec"]["template"]["spec"]
            self.assertEqual(pod["restartPolicy"], "Never")
            self.assertEqual(spec["spec"]["ttlSecondsAfterFinished"], 7776000)
            self.assertEqual(pod["containers"][0]["command"],
                             ["bash", "/scripts/restore.sh" if name.endswith("-verify") else "/scripts/backup.sh"])
            config = next(v for v in pod["volumes"] if v["name"] == "backup-scripts")["configMap"]["name"]
            self.assertTrue(any(r["kind"] == "ConfigMap" and r["metadata"]["name"] == config for r in resources))
            if name.endswith("-verify"):
                self.assertEqual(pod["containers"][1]["command"], ["bash", "/scripts/sidecar.sh"])
                self.assertTrue(any(v["name"] == "backup-scripts" for v in pod["containers"][1]["volumeMounts"]))


if __name__ == "__main__":
    unittest.main()
