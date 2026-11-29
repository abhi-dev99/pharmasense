# Deploying Pharmasense on AWS

Everything runs from **one CloudFormation stack** in one region (default `ap-south-1`). No containers, no VPC attachment, no NAT gateway, no Kafka, no Redis.

```
Browser ──HTTPS──▶ Lambda Function URL ──▶ pharmasense-api (Lambda, python3.13)
                                             ├─ serves the exported Next.js web app (static files, same origin)
                                             ├─ FastAPI: /api/v1/*  (JWT auth, hospital-scoped)
                                             ├─ forecaster: pure-Python gradient-boosted trees (no ML libraries shipped)
                                             └─▶ Aurora PostgreSQL Serverless v2  via the RDS Data API (HTTPS + IAM; scales to zero)
Secrets Manager: pharmasense/app (JWT, demo password, Meta credentials)        EventBridge Scheduler: optional daily PO batch
```

| Resource | Purpose | Cost note |
|---|---|---|
| Aurora PostgreSQL 17 Serverless v2, Data API on | database | `DbMinAcu=0` pauses after 10 idle minutes (storage only). First request after a pause takes ~15 s. Set `0.5` for a live demo (≈ US$40–50/month if left on). |
| Lambda + Function URL | API **and** web app | pennies |
| Secrets Manager (2 secrets) | credentials | ≈ US$0.80/month |
| CloudWatch Logs (14-day) | logs | pennies |
| EventBridge Scheduler | daily batch, **disabled** by default | free |

Estimated idle cost: a few dollars a month. Every resource is created by the stack and tagged `project=pharmasense`; deleting the stack removes everything it made.

## Prerequisites

AWS CLI v2 with credentials for the target account, Node 20+, Python 3.10+, and an S3 bucket for artifacts (the stack takes the Lambda zip from it).

## Deploy

```bash
REGION=ap-south-1
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
BUCKET=pharmasense-artifacts-$ACCOUNT-$REGION

# 1) artifacts bucket (once)
aws s3api create-bucket --bucket $BUCKET --region $REGION --create-bucket-configuration LocationConstraint=$REGION
aws s3api put-public-access-block --bucket $BUCKET --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true

# 2) build the package (web app + API + dependencies) and upload it
./aws/package.sh
aws s3 cp aws/build/pharmasense-api.zip s3://$BUCKET/builds/pharmasense-api.zip
aws s3 cp aws/template.yaml             s3://$BUCKET/builds/template.yaml

# 3) create the stack. Pick the default VPC's subnets (any two AZs) and generate the secrets locally.
VPC=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)
SUBNETS=$(aws ec2 describe-subnets --filters Name=vpc-id,Values=$VPC --query 'Subnets[].SubnetId' --output text | tr '\t' ',')
rand() { python3 -c "import secrets,string;print(''.join(secrets.choice(string.ascii_letters+string.digits) for _ in range($1)))"; }
DEMO_PW=$(rand 14); echo "demo password: $DEMO_PW   (also stored in Secrets Manager: pharmasense/app)"
aws cloudformation create-stack --stack-name pharmasense --region $REGION --capabilities CAPABILITY_IAM \
  --template-url https://$BUCKET.s3.$REGION.amazonaws.com/builds/template.yaml --tags Key=project,Value=pharmasense \
  --parameters ParameterKey=ArtifactBucket,ParameterValue=$BUCKET ParameterKey=ArtifactKey,ParameterValue=builds/pharmasense-api.zip \
    ParameterKey=VpcId,ParameterValue=$VPC ParameterKey=SubnetIds,ParameterValue=\"$SUBNETS\" \
    ParameterKey=DemoPassword,ParameterValue=$DEMO_PW ParameterKey=JwtSecret,ParameterValue=$(rand 64) \
    ParameterKey=RelaySharedSecret,ParameterValue=$(rand 64) ParameterKey=MetaVerifyToken,ParameterValue=$(rand 32)
aws cloudformation wait stack-create-complete --stack-name pharmasense --region $REGION       # ~10-15 min (Aurora)

# 4) create the schema and load the data (admin tasks are direct-invoke only: they are not reachable over HTTP)
invoke() { aws lambda invoke --function-name pharmasense-api --region $REGION --cli-binary-format raw-in-base64-out --payload "$1" /dev/stdout; echo; }
invoke '{"task":"migrate"}'
invoke '{"task":"seed"}'                       # if the result has "epid_remaining" > 0, repeat with {"task":"seed","offset":<epid_next_offset>}
invoke '{"task":"selftest"}'                   # expect db/model/jwt_secret all true

aws cloudformation describe-stacks --stack-name pharmasense --query 'Stacks[0].Outputs[?OutputKey==`AppUrl`].OutputValue' --output text
```

Open **AppUrl**, sign in as e.g. `godda@pharmasense.in` with the demo password. (`rajivgandhi@…` is a quiet district; `godda@`, `budaun@`, `chaibasa@` are in real malaria hotspots.)

## Your own domain (optional): pharma.munim.online

1. Request an ACM certificate **in the same region** (DNS validation) and add the validation CNAME(s) at your DNS host.
2. Update the stack with `DomainName=pharma.munim.online` and `CertificateArn=<arn>`: it adds an HTTP API in front of the same Lambda (the Function URL keeps working).
3. Create a **CNAME** `pharma` → the stack output `DomainDnsTarget`. API Gateway answers after at most 30 s, which still covers the ~15 s database resume.

## The WhatsApp router (optional): wassap.munim.online

`aws/wassap.yaml` + `aws/wassap/router.py`: one small Lambda that owns Meta's single webhook URL and forwards to Munim or Pharmasense, with a
Google-sign-in-protected flip switch. Package with `./aws/wassap/package.sh`, upload `aws/build/wassap-router.zip` and `aws/wassap.yaml`, create the stack
(`ArtifactBucket`, `CertificateArn`, `MunimWebhookUrl`, `PharmasenseWebhookUrl`, `GoogleClientId`, `AdminEmails`), then CNAME `wassap` → its `DnsTarget` output.
Details, the Google setup, the reversible Meta-callback swap and its rollback commands: [`docs/wassap.md`](../docs/wassap.md).

## Update the code

```bash
./aws/package.sh && aws s3 cp aws/build/pharmasense-api.zip s3://$BUCKET/builds/pharmasense-api.zip
aws lambda update-function-code --function-name pharmasense-api --s3-bucket $BUCKET --s3-key builds/pharmasense-api.zip
```

## Operate

* **Demo autofill (presentations only):** stack parameter `DemoAutofill=true` lets the login page's *Fill →* buttons also fill the shared password (served by `GET /api/v1/auth/demo`, which is closed with 404 otherwise). That makes the demo password public, so set it back to `false` afterwards.
* **Rotate the demo password:** `aws secretsmanager put-secret-value …` with a new `DEMO_PASSWORD`, then `invoke '{"task":"reset_demo_password"}'`.
* **Switch WhatsApp:** stack parameter `WhatsAppProvider` (`mock` | `pharmasense` | `munim` | `wassap` = follow the router), see `docs/whatsapp.md` and `docs/wassap.md`.
* **Before a live demo:** update the stack with `DbMinAcu=0.5` so the database is never paused; set it back to `0` afterwards.
* **Daily batch:** `ScheduleState=ENABLED` drafts purchase orders for HIGH-urgency drugs at 06:00 IST. (The bundled data ends in Dec 2024, so it is a replay.)
* **AI brief with Bedrock:** `BriefLlm=bedrock`. Requires Amazon Bedrock to be enabled for the account; until then the brief falls back to a deterministic template (the app never fails because of it).
* **Logs:** CloudWatch group `/aws/lambda/pharmasense-api`.

## Tear down

```bash
aws cloudformation delete-stack --stack-name pharmasense --region $REGION     # removes the database, function, secrets, schedule
aws s3 rb s3://$BUCKET --force                                                # the artifacts bucket (created outside the stack)
```
The data is reproducible from the repo (`data/build_seed.py` → `backend/seed/data`), so nothing is lost by deleting the database.

## Security notes

* The Function URL is **public** by design (the web app, Meta's webhook and the login endpoint need it). Access control is in the app: JWT on every private route, hospital scoping, HMAC on the webhook/relay, a WhatsApp allow-list.
* Admin tasks (`migrate`, `seed`, …) are reachable only by IAM-authenticated invoke.
* Secrets live in Secrets Manager. Meta credentials are deliberately **not** stack parameters.
* Use a least-privilege IAM identity to deploy rather than the account root user.
