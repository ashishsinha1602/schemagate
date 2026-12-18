# Verifying the stack against a live Autonomous Database

Run everything here in **OCI Cloud Shell**. It is already authenticated as you,
and it has `oci`, `curl` and `python3` without installing anything.

This is also the rehearsal for an OCI Marketplace listing. Oracle's review
applies the stack; a green run here is what makes that review uneventful.

## Order matters, for two reasons

`verify.sh` downloads the **released** stack zip:

```
https://github.com/ashishsinha1602/schemagate/releases/latest/download/schemagate-oci-stack.zip
```

and the stack installs a **pinned** schemagate version, `schemagate_version` in
`variables.tf`, currently `1.26.4`.

So before verifying a change:

1. the version in that pin must exist on PyPI, and
2. the GitHub release carrying the zip must be cut, or `latest` is the old one.

Check both:

```bash
# the pin the stack will install
grep -A2 'variable "schemagate_version"' variables.tf | grep default

# is it on PyPI?
curl -s https://pypi.org/pypi/schemagate/json \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["info"]["version"])'

# is the released zip the one you think it is?
curl -sI https://github.com/ashishsinha1602/schemagate/releases/latest/download/schemagate-oci-stack.zip \
  | grep -i location
```

A pin ahead of PyPI fails at `pip install` on the instance, ten minutes into an
apply. A stale zip tests the previous stack and tells you nothing.

To verify unreleased Terraform, point at your own zip instead:

```bash
ZIP_URL=https://<somewhere>/schemagate-oci-stack.zip ./verify.sh
```

## 1. The whole stack — 6/6

One command. It applies and destroys by itself:

```bash
curl -fsSL https://raw.githubusercontent.com/ashishsinha1602/schemagate/main/oci/stack/verify.sh -o verify.sh
chmod +x verify.sh
./verify.sh
```

Roughly 20 minutes, most of it step 4. What each step proves:

| Step | What it proves |
|---|---|
| 1/6 Inputs | compartment, region, SSH key, and that the zip has `.tf` at its root — Resource Manager refuses it otherwise |
| 2/6 Stack | Resource Manager accepts the released zip and `schema.yaml` renders |
| 3/6 Plan | the Terraform is valid against a real tenancy, not just `terraform validate` |
| 4/6 Apply | a VM and an Autonomous Database actually come up, ~10 min |
| 5/6 Machine | the MCP endpoint answers on 8765, the instance reaches the database through the ACL, and keyless cataloguing through the instance principal writes real descriptions |
| 6/6 | `CERTIFIED` |

**Step 5 is the one that catches real breakage**, because it tests the machine
rather than the plan: cloud-init installed Python and schemagate, the database
resolved, the ACL lets the instance in, and OCI Generative AI answered with no
API key anywhere. A plan can be perfect while all of that fails.

`6/6 CERTIFIED` means the stack is good and the listing will survive review.

## 2. If step 5 hangs

It waits 15 minutes for the MCP port. If it gives up, it prints the instance's
own account of itself before exiting: the `.ready` marker, the database-resolve
log, `cloud-init status --long`, any OOM kill, and the tail of
`cloud-init-output.log`.

The usual cause is the shape running out of memory during the install. Retry on
the ARM shape, also Always Free:

```bash
SHAPE=VM.Standard.A1.Flex ./verify.sh
```

## 3. Keeping it up to look at

```bash
KEEP=1 ./verify.sh
```

All six checks still run; the stack is left standing and the stack id and
destroy commands are printed. SSH in with the key `verify.sh` writes to
`~/.schemagate-verify-key`:

```bash
ssh -i ~/.schemagate-verify-key opc@<IP>
```

Worth reading on the instance:

```bash
sudo cat /etc/schemagate/catalog.json      # what cataloguing wrote
sudo tail -40 /var/log/schemagate-catalog.log
sudo tail -40 /var/log/schemagate-resolve-db.log
systemctl status schemagate-mcp
```

To check reflection against the database the stack built:

```bash
sudo bash -lc 'set -a; . /etc/schemagate.env; set +a; /opt/schemagate/bin/python - <<"PY"
import json, os, time
import sqlalchemy as sa
from schemagate import Catalog
import schemagate

eng = sa.create_engine(os.environ["SCHEMAGATE_DATABASE_URL"],
                       connect_args=json.loads(os.environ["SCHEMAGATE_CONNECT_ARGS"]))
queries = []
sa.event.listen(eng, "before_cursor_execute",
                lambda *a, **k: queries.append(a[2]))

t0 = time.time()
cat = Catalog().bootstrap(eng)
print("schemagate :", schemagate.__version__)
print("objects    :", len(cat._docs))
print("bootstrap  : %.1fs" % (time.time() - t0))
print("queries    :", len(queries), "-- should be a few, never one per table")
bad = [f"{d.name}.{c.name}" for d in cat._docs.values() for c in d.columns
       if str(c.type).upper() in ("NULL", "NULLTYPE")]
print("NULL types :", bad[:5] or "none")
PY'
```

**Pass:** the version matches the pin, `queries` is a small number rather than
one per table, and `NULL types` is `none`.

A query count near the object count means reflection is going per table, which
is the difference between a two-second connect and a two-minute one on a large
schema. A `NULL` type means a column SQLAlchemy could not render never got its
real type, and a model would see `NULL` where `SDO_GEOMETRY` or `VECTOR` belongs.

## 4. Tear down

```bash
oci resource-manager job create-destroy-job --stack-id <STACK_ID> --execution-plan-strategy AUTO_APPROVED
oci resource-manager stack delete --stack-id <STACK_ID> --force
```

`verify.sh` prints both with the id filled in whenever it exits before
destroying.

**Check the database is really gone.** Always Free allows two Autonomous
Databases per tenancy; a leftover from an interrupted run is what makes the
next apply fail with `adb-free-count`:

```bash
oci db autonomous-database list --compartment-id <COMPARTMENT_OCID> \
  --query 'data[?"lifecycle-state"!=`TERMINATED`].{name:"display-name",state:"lifecycle-state"}' \
  --output table
```
