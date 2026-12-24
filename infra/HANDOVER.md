# order-voice AWS stack: hand-over

**Read first: the API load balancer is HTTP only.** `POST /turn` carries a bearer token, and on
HTTP it crosses the network in clear text between the one allowed CIDR and the ALB. The plan
(`2026-12-09-order-voice-aws-deploy.md`, "TLS and a custom domain" under not built, and the Network
note) accepts this explicitly for a short-lived, IP-restricted test stack, so it was kept, not
changed. Use a throwaway token, apply only with a narrow `allowed_cidr`, and destroy the stack when
done. Production needs TLS (a certificate and a listener on 443) before any real token is used.

Status: **validated, not applied.** Terraform validates: yes (2026-12-17, the official
`hashicorp/terraform:1.9.8` image, AWS provider 5.100.0; `fmt -check` clean). `plan` has never been
run, so anything only AWS can reject is still unknown. **The stack ran: no (not applied).** Nothing here has touched an AWS account. No account id, key or secret is in this
repo or this file.

Report label: *built and run locally* for the code, *infrastructure validated* for `infra/`. Nothing
is *deployed and smoke-tested*.

## Resources (55 `resource` blocks in `infra/*.tf`)

VPC 1, internet gateway 1, subnets 2 public + 2 private, route tables 2 and associations 2 each,
security groups 3 with 4 ingress and 2 egress rules, ALB 1 with a target group and listener,
SQS 2 (queue and dead-letter queue), S3 bucket with public-access block, encryption, versioning
and a TLS-only policy, ECR 1, RDS 1 and a subnet group, ECS cluster 1, task definitions 3,
services 3, autoscaling target and policy, Cloud Map namespace and service, IAM roles 4 with 4
inline policies and 1 attachment, log groups 3, alarms 2, one secret container, one budget.
There is no NAT gateway, no IAM user and no access key. The test compares this count to the
`resource` blocks in the files.

## Estimated cost per day

Every figure in this section is an **unsourced estimate from memory**: no price page was checked,
and the region (eu-central-1) is a guess. Order of magnitude only; verify against the AWS price
list or the pricing calculator before relying on any number.

| Item (at worker maximum, 2 tasks) | Estimate, USD/h (unsourced) |
|---|---|
| Fargate workers, 1 vCPU / 4 GB each | about 0.14 |
| Fargate API, 0.25 vCPU / 0.5 GB | about 0.02 |
| Fargate MLflow, 0.5 vCPU / 1 GB | about 0.03 |
| ALB | about 0.03 to 0.05 |
| RDS db.t4g.micro, plus 20 GB gp3 (about 0.06/day) | about 0.02 |
| Public IPv4 addresses | about 0.03 |
| Total (unsourced) | about 0.25 to 0.30, so roughly 6 to 7 per day |

Bedrock is extra and is bounded only by `spend_cap_usd`; no model price is known yet.

## Planned maximum time up: 4 hours

4 h x 0.30 USD/h = 1.20 USD of infrastructure by the unsourced estimate above, plus at most
`spend_cap_usd` of model spend. The arithmetic is exact; the 0.30 is not a sourced figure.

## What stops spend, what only warns, what is not built

- **Stops:** the Postgres spend ledger refuses a model call over `spend_cap_usd` (and when it
  cannot be read); `terraform destroy`.
- **Only warns:** the AWS Budget (email at 50, 80, 100 percent actual and 100 percent forecast);
  the CloudWatch alarms (they have no action, so they notify nobody until you add one).
- **Not built:** an automatic shutdown after 4 hours, a stop on a budget breach, TLS on the ALB
  (HTTP only, so bearer tokens cross the network in clear text from your CIDR), a second API task
  (the rate limiter is in-process), a remote state backend, a Postgres checkpointer (the agents use
  SQLite).

## Known limits, kept on purpose or owed

| Limit | Effect | Before production |
|---|---|---|
| A worker killed during a model call leaves its spend reservation open | The cap fills early and calls are refused; money is never undercounted. A person clears it: check the provider's bill for that call, then close the row in `ops.spend_ledger` | A reconcile step against the provider's usage records |
| API and worker log in to Postgres with the RDS master user | A compromised task can change any table | One database role per service with only the rights it uses |
| MLflow has no login and shares a security group with the other tasks | Any task in the group can read and write runs. It is not reachable from the internet | Its own security group and a login |
| No database backups or final snapshot; the bucket is emptied on destroy | `destroy` loses every order and log | Backups, `deletion_protection`, no `force_destroy` |
| A customer's question or a rep review waits in the SQLite checkpoint on one task's disk | If that task is replaced, the waiting order cannot be resumed. No API route answers it yet either | A Postgres checkpointer and a resume route |

The first four do not matter for a four-hour stack holding made-up data. They do for real orders.

## Before apply: checklist (commands for Ramsey, not run)

1. `terraform -chdir=infra init && terraform -chdir=infra fmt -check && terraform -chdir=infra validate`.
   All three passed on 2026-12-17; `.terraform.lock.hcl` pins the provider and belongs in the commit.
2. Copy `infra/terraform.tfvars.example` to `infra/terraform.tfvars` and set every value. Measure
   `p99_processing_s` first; `visibility_timeout_seconds` must be at least
   `timeout_s * (retries + 1) * candidates + 30`. Pick Bedrock model ids you are entitled to and
   record their prices before the first live call.
3. Confirm the account and region with `aws sts get-caller-identity` (do not paste the output into the repo).
4. Pack the model files. First enter the Bedrock model id and its price in
   `runs/ai/order-voice/configs/gw-bedrock.json` (the worker refuses to start while they are empty;
   that file travels with the packed set). Then, from `runs/ai/order-voice/`:
   `PYTHONPATH=src uv run python -m order_voice.cli pack-assets --tuned models/tuned-ff9ab28589aa --out <new folder>`.
   It writes about 490 MB and prints `assets_manifest_sha256`; put that in `terraform.tfvars`. The
   worker loads only files that match it. Change any file and you pack, upload and apply again.
   Use a model id that Bedrock serves in the region under that exact id: the worker's role allows
   `foundation-model/<id>` only, so a cross-region profile id (`eu.` prefix) would be denied.
5. `terraform -chdir=infra plan` and read it for anything public.

## Apply, smoke, destroy

```
terraform -chdir=infra apply
# upload the packed folder: aws s3 cp --recursive <folder> s3://<bucket>/models/
#   until it is there the worker refuses, exits and ECS starts it again; that is expected
# push the image: build from the repo root, tag with the ecr_url output, docker push
# put the API token digest table into the order-voice/api-tokens secret (the container is empty)
# apply the SQL in runs/ai/order-voice/sql/ to the database (the DB is private: use an ECS exec or a one-off task)
# smoke: POST /turn with a bearer token and an Idempotency-Key header (8 to 128 printable
#   characters, new for each order), then GET /turn/{request_id}; read the worker log.
#   Send the same POST twice with one key: it must return the same request_id and write one order
terraform -chdir=infra destroy
```

Back up `infra/terraform.tfstate` to a private folder right after apply. It is git-ignored.

## Runbook

- **Poison message:** the queue moves a message to the dead-letter queue after 3 receives. The
  alarm `order-voice-dlq-not-empty` shows it. Read it with `aws sqs receive-message` on the DLQ
  (4 day retention), fix the cause, then delete it or redrive it.
- **Half-applied:** run `terraform apply` again; it is idempotent for what exists. If a resource is
  stuck, `terraform state list` then fix, or destroy.
- **Half-destroyed:** run `terraform destroy` again. Known blockers: a non-empty bucket
  (`force_destroy` is set), images in ECR (`force_delete` is set), the RDS instance (no deletion
  protection, no final snapshot).
- **Lost state:** do not re-apply (it would collide on names). List what exists with the commands below,
  delete it in the console or import it, and start clean.
- **Secret deletion window:** the directly created secret uses a recovery window of 0 days, so
  destroy removes it at once. The RDS-managed secret follows RDS.

## Report sidecar

`reports/aws-deploy.summary.json` fields, each null if unmeasured: `run_id`, `subset`,
`deployed_scores`, `local_scores`, `e2e_ms_mean`, `e2e_ms_p99`, `hours_up`, `bedrock_spend_usd`,
`provider_kind`. Nothing has been measured, so there is no sidecar yet.

## After destroy: list what remains (commands for Ramsey, not run)

```
aws ecs list-clusters
aws rds describe-db-instances
aws sqs list-queues --queue-name-prefix order-voice
aws s3 ls | grep order-voice
aws ecr describe-repositories
aws elbv2 describe-load-balancers
aws ec2 describe-vpcs --filters Name=tag:Project,Values=order-voice
aws secretsmanager list-secrets --filters Key=name,Values=order-voice
aws logs describe-log-groups --log-group-name-prefix /order-voice
```

Every resource carries the tag `Project=order-voice` (provider default tags), except where a
resource type does not support tags.

## Not verified

- Anything `validate` cannot see: values AWS rejects, quotas, IAM rights that turn out too narrow.
  `plan` was never run.
- That RDS accepts `engine_version = "16"` and `manage_master_user_password` together with `username`.
- That the task secret reference `<arn>:password::` matches the RDS-managed secret's JSON keys.
- All cost figures; the Cloud Map and MLflow wiring; that MLflow can start without a backend store.
- Everything about a live Bedrock, SQS, S3 or Postgres-on-RDS call. The model download ran in Compose
  against a local stand-in for S3, so the bucket policy and the worker's role are untested.
- How long the worker takes to start on 1 vCPU with all of group A's distributors indexed; the
  Compose run indexed one.
