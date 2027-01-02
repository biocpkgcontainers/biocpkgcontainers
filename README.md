# biocpkgcontainers

Container images for Bioconductor packages, published under
`ghcr.io/biocpkgcontainers`. Every Bioconductor software package has an image
with the package, its dependencies and the packages it suggests. Combination
images hold a requested set of packages from Bioconductor and CRAN.

```sh
docker pull ghcr.io/biocpkgcontainers/deseq2:3.24
```

Find a package's image at [biocpkgcontainers.org](https://biocpkgcontainers.org)
and request a combination at
[biocpkgcontainers.org/request](https://biocpkgcontainers.org/request).

## Status

The project is in preview:

- Package images are published in stages and not all of them are public yet.
  [biocpkgcontainers.org](https://biocpkgcontainers.org) shows for each image
  whether it can be pulled.
- There are no `bioc2u` images for Bioconductor 3.24 yet. They are built once
  `ghcr.io/bioconductor/bioc2u-user:noble-bioc-3.24` exists.
- Combination requests are not open yet.
- The GitHub Releases with r-universe binaries are still being added to the
  package repositories.

## Images

### Names

| Image | Repository |
|---|---|
| Package, `bioconductor` base | `ghcr.io/biocpkgcontainers/<package>` |
| Package, `bioc2u` base | `ghcr.io/biocpkgcontainers/bioc2u-<package>` |
| Combination, `bioconductor` base | `ghcr.io/biocpkgcontainers/combo-<id>` |
| Combination, `bioc2u` base | `ghcr.io/biocpkgcontainers/combo-bioc2u-<id>` |

`<package>` is the R package name in lowercase. `<id>` is a 16-character combo
id or an approved custom name.

### Tags

| Bioconductor branch | Tags |
|---|---|
| release | `<x>.<y>` of the current release, such as `3.24`, the same image as `RELEASE_<x>_<y>`, and `release` |
| devel | `devel` |

Bioconductor versions come from
[bioconductor.org/config.yaml](https://bioconductor.org/config.yaml). The
`<x>.<y>` and `RELEASE_<x>_<y>` tags are no longer updated once the next
release replaces it.

```text
ghcr.io/biocpkgcontainers/deseq2:3.24
ghcr.io/biocpkgcontainers/deseq2:RELEASE_3_24
ghcr.io/biocpkgcontainers/deseq2:release
ghcr.io/biocpkgcontainers/deseq2:devel
```

### Bases

| Variant | Base image | Branches |
|---|---|---|
| `bioconductor` | `ghcr.io/bioconductor/bioconductor:RELEASE_<x>_<y>` for release, `ghcr.io/bioconductor/bioconductor:devel` for devel | release, devel |
| `bioc2u` | `ghcr.io/bioconductor/bioc2u-user:noble-bioc-<version>` | release |

A build uses the base pinned by digest. Packages are installed with
`BiocManager::install()` from the repositories the base is configured for. On
`bioc2u`, bspm installs the Debian binary packages (`r-bioc-*`, `r-cran-*`)
where they exist; the rest are installed from source.

### Contents

A package image adds to its base:

- the package;
- its strong dependencies (`Depends`, `Imports`, `LinkingTo`), recursively;
- every package in its `Suggests`, each with its strong dependencies.

Packages suggested by suggested packages are not installed. A suggested package
that is in no repository is skipped; a strong dependency that is in no
repository means the image is not built. Packages with priority `base` come with
R, and packages the base already has at the resolved version or newer are not
reinstalled. An image installs at most 2,500 packages (`limits.max_install`).

A combination image applies the same rules to each package of its spec, with
dependencies and Suggests chosen per package.

A build fails and nothing is pushed when a resolved package does not install or
a package requested with its dependencies does not load with
`requireNamespace()`.

Every image records its build in `/usr/local/share/biocpkgcontainers`:

| File | Contents |
|---|---|
| `spec.json` | Requested packages with their `deps` and `suggests` settings |
| `lock.tsv` | Every resolved package and its version |
| `installed.tsv` | Installed version of each resolved package |
| `missing.txt` | Resolved packages that did not install |
| `load-failures.txt` | Requested packages that failed to load |

and in its labels:

| Label | Value |
|---|---|
| `org.opencontainers.image.source` | For a package image, the repository named after the package in the image owner's account when it exists; otherwise this repository |
| `org.biocpkgcontainers.kind` | `package` or `combo` |
| `org.biocpkgcontainers.id` | Package name or combo id |
| `org.biocpkgcontainers.spec` | Canonical spec JSON |
| `org.biocpkgcontainers.branch` | `devel` or `RELEASE_<x>_<y>` |
| `org.biocpkgcontainers.bioc-version` | Bioconductor version, such as `3.23` |
| `org.biocpkgcontainers.variant` | `bioconductor` or `bioc2u` |
| `org.biocpkgcontainers.base` | Base image pinned by digest |
| `org.biocpkgcontainers.fingerprint` | Build fingerprint |

## Combination images

Combination requests are not open yet.

The [request page](https://biocpkgcontainers.org/request) takes 1 to 100
packages from Bioconductor or CRAN, whether to install each one's dependencies
and Suggests, and 1 to 4 targets (branch and variant). A request adds
`specs/<id>.json` to the
[combos repository](https://github.com/biocpkgcontainers/combos) and starts a
build of its new targets. The id is computed from the packages and their
settings, so the same combination always has the same images; requesting it
again adds any new targets. The images and builds of a combination are listed at
`https://biocpkgcontainers.org/c/<id>`.

A request can also ask for a custom name. It opens a pull request in the combos
repository; after the pull request is merged, the images are also published
with `<name>` in place of the id and the same tags. The combos repository
documents the file format, the id computation and the rules for names.

## Package repositories

Each Bioconductor software package of the current release and devel has a
repository named after it in the
[biocpkgcontainers](https://github.com/biocpkgcontainers) organization, such as
[DNAcopy](https://github.com/biocpkgcontainers/DNAcopy). It is a read-only copy
of the package's git branches from [github.com/bioc](https://github.com/bioc),
or from [git.bioconductor.org](https://git.bioconductor.org) for packages
missing there, with Actions, issues, wiki and projects turned off. Report
problems with a package to its Bioconductor maintainers.

Each package repository has GitHub Releases with R binary packages copied from
[r-universe](https://r-universe.dev): one release for the current Bioconductor
release and one pre-release for Bioconductor devel. A release holds the source
tarball and binaries for Windows, macOS and Ubuntu 26.04 (x86_64 and ARM)
built for that version's R; devel has no macOS binaries yet. Install a file
with `install.packages("<file URL>", repos = NULL)`, after installing the
package's dependencies.

The `releases.yml` workflow runs hourly at minute 41. Each round makes at most
450 writes (`max_writes`: releases, uploads and deletions); while work remains,
the run starts another round an hour later, for up to five hours.

The `mirror.yml` workflow runs hourly at minute 47. A new repository gets every
branch of its package; after that, `devel` and the `RELEASE_<x>_<y>` branches
are updated when they change upstream, including history rewrites. At most 400
repositories (`max_create`) are created per round. When GitHub's content limit
stops creation, the run starts another round an hour later, for up to four
hours; the rest wait for the next run. A branch GitHub refuses, because its
history holds a detected secret or a file over 100 MB, is left out and listed
in the run summary; a package whose `devel` branch is refused gets no copy.
The packages listed in `config/redact/packages.txt` are copied with the
credentials in their history replaced by `REDACTED`, using `git filter-repo`
with the rules in `config/redact/rules.txt`, so their commit ids differ from
upstream. The packages listed in `config/mirror-skip.txt` get no copy.

## Rebuilds

The fingerprint of an image is the SHA-256 of:

- `builder/Dockerfile`, `builder/install.R`, `builder/resolve.R` and
  `builder/sysreqs.sh`;
- the digest of the base image;
- the `org.opencontainers.image.source` repository;
- the canonical spec;
- every resolved package and version, and on `bioc2u` the candidate Debian
  package version.

The Build images workflow runs daily at 04:17 UTC. It resolves every image
inside its pinned base and builds the images that do not exist or whose
`org.biocpkgcontainers.fingerprint` label differs from the new fingerprint. A
custom-name repository that lacks the current image of its combination gets a
copy of it.

A package image whose package has a repository in the organization is built
to `ghcr.io/biocpkgcontainers/build-staging` and then copied to its published
references by the publish job, which runs no package code. GitHub lists such an
image under the package's repository.

Images are packed into batches by estimated build cost, one build job per
batch: package images before combination images and, within each kind, new
images first, then outdated ones, then those whose last build failed. Batches
beyond `batching.max_jobs` (250) wait for the next run; up to
`batching.retry_jobs` (25) of the jobs go to images whose last build failed. After `n` consecutive
failed builds an image waits 2^(n-1) days, at most 16, before it is built
again; a change to the builder files, or a run with `force` or `ids`, retries
it at once.

### Large packages

The packages of an image are installed in one layer. The data packages listed in
`own_layer` of `config/project.json`, about 6 GB each, get a layer of their own,
which keeps each upload to ghcr.io short enough to finish.

### Held packages

`builder/holds.tsv` lists CRAN packages installed at an older version because a
Bioconductor package does not build with the current one. Each row has the held
`package` and `version`, the `sha256` of its source in the CRAN archive, the
package and version that need it (`used_by`, `used_by_version`), and the
packages that only the held version `requires`. A hold applies to the images
that contain `used_by` at `used_by_version`, so it ends when that package is
updated. It does not apply when another package in the image asks for a later
version, or on `bioc2u`. A new hold changes the resolved versions, and so the
fingerprint, of the images it applies to. Those whose last build failed still
wait for their retry, or for a run with `ids`.

## Workflows

| Workflow | Runs | Does |
|---|---|---|
| `build.yml` | Daily at 04:17 UTC, on request from the site, manually | Plans, builds and publishes images; records failures on the `build-state` branch |
| `conda.yml` | Manually | Copies Bioconductor conda packages to `ghcr.io/biocpkgcontainers/bioconductor-<name>`, one package per conda package |
| `index.yml` | Daily at 03:41 UTC, manually | Builds the package index of both branches on the `data` branch, read by the site |
| `mirror.yml` | Hourly at minute 47, manually | Creates and updates the package repositories |
| `releases.yml` | Hourly at minute 41, manually | Adds r-universe binaries to the package repositories as releases |
| `alias.yml` | When a custom name is merged in the combos repository | Copies a combination's images to the custom name |
| `test.yml` | Pushes to `devel`, pull requests | Python, R and site tests |

Inputs of `build.yml`:

| Input | Default | Effect |
|---|---|---|
| `scope` | `all` | `all`, `packages` or `combos` |
| `ids` | `[]` | JSON list of package names or combo ids; `[]` for every image in scope |
| `branches` | `release,devel` | Comma-separated branches |
| `variants` | `bioconductor,bioc2u` | Comma-separated variants |
| `force` | `false` | Rebuild images that are up to date |
| `max_jobs` | `250` | Maximum build jobs; further batches wait for a later run |
| `max_parallel` | `16` | Maximum concurrent build jobs |
| `dry_run` | `false` | Plan without building |

## Planning and building locally

Requirements: Docker, Python 3.11 or later (standard library only) and network
access to ghcr.io and bioconductor.org.

### Plan

```sh
python3 scripts/plan.py --out plan --scope packages --ids '["DESeq2","limma"]' \
  --branches release --variants bioconductor
```

`plan.py` pulls the base of each target, runs `resolve.R` inside it and
compares the fingerprints with the labels in the registry. Package images are
planned for the targets in `package_targets` of `config/project.json`;
combination images only when `--combos-dir` is given. The packages listed in
`package_skip`, which cannot be built on the GitHub runners, are planned only
when `--ids` names them. It writes:

| File | Contents |
|---|---|
| `plan/plan.json` | Build matrix and summary |
| `plan/batches/<n>.json` | One batch per build job |
| `plan/resolution.json` | Resolution result of every image |
| `plan/summary.md` | Summary tables |

| Option | Default | Effect |
|---|---|---|
| `--out DIR` | required | Output directory; `DIR/batches` must be empty |
| `--scope` | `all` | `all`, `packages` or `combos` |
| `--ids JSON` | every image | JSON list of package names or combo ids |
| `--branches` | `release,devel` | Comma-separated branches |
| `--variants` | `bioconductor,bioc2u` | Comma-separated variants |
| `--combos-dir DIR` | none | Checkout of the combos repository |
| `--package-repos FILE` | none | Repository names of the owner, one per line, for `org.opencontainers.image.source` |
| `--force` | off | Plan images that are up to date |
| `--only-missing` | off | Plan only images missing from one of their repositories |
| `--failures FILE` | none | `failures.json` of earlier runs, for the retry delay |
| `--max-jobs`, `--max-weight`, `--max-items` | `batching` in the configuration | Batch limits |
| `--owner` | `github.owner` in the configuration | Registry owner |
| `--config` | `config/project.json` | Project configuration |
| `--builder-dir` | `builder` | Builder files used for resolution and the fingerprint |
| `--prune-bases` | off | Remove each base image once its target is planned |

### Build a batch

```sh
python3 scripts/build_batch.py --batch plan/batches/1.json --builder-dir builder \
  --workdir /tmp/bpc --results results.json --strict
```

`build_batch.py` builds the images of a batch whose fingerprint changed;
`--force` builds all of them and `--push` pushes them. After each image it
removes the image and runs `docker builder prune --force`, which clears the
Docker build cache.

Before each image it rewrites the results file and the step summary, with that
image as `failed` and the images after it as `deferred`, so a job that is
killed keeps the results of the images it finished. With `--time-budget
SECONDS`, no image is started once that many seconds have passed and the rest
are `deferred`; the build action passes 18000 (input `time-budget`). A
`deferred` image neither adds to nor clears its failure record.

### Resolve and build one image

`resolve.R` runs inside a base image and resolves against that image's
repositories:

```text
Rscript resolve.R --in=items.json --out=locks.json [--max-install=2500]
Rscript resolve.R --list=BioCsoft[,BioCexp] --out=packages.json
```

`--in` reads `{"items": [{"key", "spec"}]}` and writes, for each key, `ok`,
`error`, `lock` (rows of `package`, `version`, `repo`, `needs_compilation`, and
`apt` on `bioc2u`) and `dropped` (suggested packages in no repository). `--list`
writes the packages of the named repositories.

To build one image that stays in the local Docker image store:

```sh
base=ghcr.io/bioconductor/bioconductor:RELEASE_3_23
mkdir -p work ctx
cat > work/items.json <<'EOF'
{"items": [{"key": "DESeq2", "spec": {"schema": 1,
  "packages": [{"name": "DESeq2", "deps": true, "suggests": true}]}}]}
EOF
docker run --rm -v "$PWD/builder:/builder:ro" -v "$PWD/work:/work" "$base" \
  Rscript /builder/resolve.R --in=/work/items.json --out=/work/locks.json

cp builder/install.R builder/sysreqs.sh builder/holds.tsv ctx/
jq '.items[0].spec' work/items.json > ctx/spec.json
jq -r '"package\tversion", (.items.DESeq2.lock[] | "\(.package)\t\(.version)")' \
  work/locks.json > ctx/lock.tsv
docker build -f builder/Dockerfile --build-arg BASE_IMAGE="$base" -t deseq2:release ctx
```

`--build-arg STRICT=0` keeps the image when packages are missing or fail to
load.

## Repository layout

| Path | Contents |
|---|---|
| `builder/` | `Dockerfile`, `install.R`, `resolve.R`, `sysreqs.sh` (system libraries that some packages need and the base images lack), `holds.tsv` (packages kept at an older version) and `action.yml`, the composite action that builds one batch |
| `scripts/plan.py` | Build planner |
| `scripts/build_batch.py` | Resolves, builds and pushes the images of one batch |
| `scripts/publish.py` | Copies staged package images to their published references |
| `scripts/conda_copy.py` | Copies conda packages from a channel registry to one package per conda package |
| `scripts/alias.py` | Copies a combination's images to an approved custom name |
| `scripts/combos.py` | Validates the combos repository and computes combo ids |
| `scripts/record_failures.py` | Updates `failures.json` from the results of a run |
| `scripts/mirror.py` | Creates the package repositories and copies their branches from upstream |
| `scripts/releases.py` | Copies r-universe binaries to releases of the package repositories |
| `scripts/index.R` | Package index read by the site |
| `scripts/bpc/` | Python modules shared by the scripts |
| `config/project.json` | Owner, image names, tags, bases, targets and limits |
| `site/` | Cloudflare Worker and web interface of biocpkgcontainers.org |
| `tests/python/`, `tests/r/` | Python and R tests |
| `tests/vectors/combo-id.json` | Combo id test vectors shared by the Python and site tests |
| `.github/workflows/` | Workflows listed above |

The site serves `/` (package images), `/request` (combination requests) and
`/c/<id>` (combination status), and its API under `/api/`.

## Tests

| Suite | Command |
|---|---|
| Python | `python3 -m unittest discover -s tests/python -t .` |
| R | `Rscript tests/r/run.R` (needs jsonlite) |
| Site | `cd site && npm ci && npm run typecheck && npm test` (Node 22.19 or later) |

`test.yml` runs the three suites on pushes to `devel` and on pull requests.
