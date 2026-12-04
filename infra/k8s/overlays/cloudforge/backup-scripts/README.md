# MongoDB job reports

The cloudforge overlay replaces the CronJobs' inline commands with these
ConfigMap-mounted scripts. A successful backup report counts compressed bytes
only after each upload, including the registry. A restore compares live source
document counts with restored counts; changes since the backup can cause a
mismatch even if the archive is valid. Restore tiers are selected by live
logical data size and duplicates are omitted.
The application currently generates `vv_` plus twelve lowercase SHA-256 hex
digits. Discovery also preserves older `vv_` names with MongoDB-valid
punctuation; URI components are escaped and control characters are rejected.
Dots are not valid MongoDB database-name characters. Restore loads the archive
into the isolated scratch instance under its original database name, dropping
that scratch database before and after each comparison. This avoids treating
literal wildcard characters in a legacy database name as namespace patterns.

Each pod writes one attempt to
`monitoring/v1/attempts/<backup|restore>/<job-name>/<pod-name>.json` in the
existing bucket. Failed report uploads fail the container. A report alone is
not proof that its Job completed successfully: consumers must reconcile Job
conditions and pod reports. Retries use separate pods, and thus separate keys.
Only Jobs labelled `vinylvault.cloudforge.cc/report-schema: v1` are eligible
for report reconciliation; older Jobs predate this instrumentation.
The exporter finalizes Job outcomes; attempts do not publish final records.
Credentials and raw command failures are not included in reports.

The verify container signals the scratch MongoDB sidecar before publishing its
report, including on ordinary early failures and termination signals. SIGKILL,
node loss, init failures, and pods that cannot start may prevent reporting or
cleanup. The 24-hour Job deadline bounds hung attempts; the monitoring
component must infer failed or unknown outcomes from Kubernetes Job state.
Jobs have a 90-day TTL and high history limits; over 10,000 retained successes
or failures of one CronJob can still cause earlier history pruning. Monitoring
outages exceeding the retained Job window can lose unfinalized outcomes.

Exclude `monitoring/v1/` from S3 lifecycle deletion unless a policy explicitly
preserves at least seven restore attempts and the latest successful backup and
restore, including after long gaps. Archives have separate retention needs.
The jobs need write access to this prefix in addition to existing archive
access. No historical run success is inferred from older archives.

Run the isolated tests with Python, PyYAML, and kubectl:

```sh
python3 -m unittest discover -s infra/k8s/overlays/cloudforge/backup-scripts -p 'test_*.py'
```
