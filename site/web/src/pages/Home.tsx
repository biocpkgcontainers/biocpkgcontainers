import { useState } from "preact/hooks";
import { configResource, metaResource } from "../api";
import { Command } from "../components/Copy";
import { Icon } from "../components/Icon";
import { AvailabilityChip, useAvailability } from "../components/PublishedImage";
import { RefAnatomy } from "../components/RefAnatomy";
import { dataOf, useDocumentTitle, useNaming, useResource } from "../hooks";
import { requestsOpen } from "../lib/requests";
import { branchLabel, versionOf } from "../lib/labels";
import { biocBranch, imageRefs, repositoryName } from "../lib/naming";
import { BASE_IMAGES } from "../lib/project";
import { Link } from "../router";
import { PackageFinder, type PackageImage } from "./PackageFinder";

const STEPS = [
  {
    title: "Resolve inside the base",
    body: "R resolves every dependency inside the exact base image the build uses, pinned by digest, against the repositories that image is set up for.",
  },
  {
    title: "Install with Dependencies and Suggests",
    body: "A package image installs the package, everything it Depends on, Imports and links to, and every package it Suggests together with their own dependencies.",
  },
  {
    title: "Rebuild when anything changes",
    body: "A daily check fingerprints the base digest, the build scripts and every resolved package version. An image is rebuilt only when that fingerprint changes.",
  },
];

const REPORT_FILES = [
  { file: "spec.json", body: "The packages the image was built for, with their Dependencies and Suggests settings." },
  { file: "lock.tsv", body: "Every package resolved for the image, with the version chosen." },
  { file: "installed.tsv", body: "The package versions installed in the image after the build." },
  { file: "missing.txt", body: "Resolved packages that did not install." },
  { file: "load-failures.txt", body: "Requested packages that failed to load." },
];

const REPORT_DIR = "/usr/local/share/biocpkgcontainers";

const DEFAULT_EXAMPLE: PackageImage = { name: "DESeq2", target: { branch: "release", variant: "bioconductor" } };

export function Home() {
  useDocumentTitle("");
  const naming = useNaming();
  const meta = dataOf(useResource(metaResource()));
  const config = dataOf(useResource(configResource()));
  const closed = config !== null && !requestsOpen(config);
  const [chosen, setChosen] = useState<PackageImage | null>(null);

  const release = versionOf(meta, "release");
  const devel = versionOf(meta, "devel");
  const releaseTag = release ?? "x.y";
  const releaseBranch = biocBranch("release", release) ?? "RELEASE_x_y";
  const bioc2uRelease = meta?.branches.release?.bioc2u ?? true;
  const example = chosen ?? DEFAULT_EXAMPLE;
  const { branch, variant } = example.target;
  const exampleRef = imageRefs(naming, "package", variant, example.name, branch, versionOf(meta, branch))[0] ?? "";
  const exampleState = useAvailability(exampleRef === "" ? undefined : exampleRef);

  return (
    <>
      <section class="hero wrap" aria-labelledby="page-title">
        <div class="hero__text">
          <h1 id="page-title" class="hero__title" tabIndex={-1}>
            Container images for every Bioconductor software package, rebuilt whenever anything inside them changes.
          </h1>
          <p class="hero__lede">
            Each image starts from an official Bioconductor base and adds one package with everything it needs. Pull it
            and run R with the package ready to load. For several packages in one image, request a combination.
          </p>
          <div class="hero__actions">
            <Link href="/request" class="btn btn--primary">
              Request a combination image
            </Link>
            <a href="#how" class="btn btn--secondary">
              How images are built
            </a>
          </div>
          {closed && (
            <p class="hero__note">Combination requests are not open yet. You can already plan one and see its image names.</p>
          )}
        </div>
        <div class="hero__finder card">
          <PackageFinder onChoose={setChosen} />
        </div>
      </section>

      <div class="wrap">
        <RefAnatomy
          imageRef={exampleRef}
          caption={chosen ? `How the ${chosen.name} image is named` : "How image names are put together"}
        />
      </div>

      <section id="how" class="section wrap" aria-labelledby="how-title">
        <header class="section__head">
          <h2 id="how-title">How images are built</h2>
          <p>The same three steps run for every image, every day, in public GitHub Actions workflows.</p>
        </header>
        <ol class="steps">
          {STEPS.map((step, i) => (
            <li key={step.title} class="step">
              <span class="step__number" aria-hidden="true">
                {i + 1}
              </span>
              <h3 class="step__title">{step.title}</h3>
              <p class="step__body">{step.body}</p>
            </li>
          ))}
        </ol>
      </section>

      <section class="section wrap" aria-labelledby="variants-title">
        <header class="section__head">
          <h2 id="variants-title">Two bases</h2>
          {bioc2uRelease ? (
            <p>
              Every package image comes on the Bioconductor base. Release images also come on bioc2u, an Ubuntu base that
              installs R packages as system binaries.
            </p>
          ) : (
            <p>
              Every package image comes on the Bioconductor base. Release images will also come on bioc2u, an Ubuntu base
              that installs R packages as system binaries, once bioc2u publishes a base for Bioconductor{" "}
              {release ?? "release"}.
            </p>
          )}
        </header>
        <div class="table-scroll">
          <table class="table">
            <thead>
              <tr>
                <th scope="col">Base</th>
                <th scope="col">Base image</th>
                <th scope="col">Image repository</th>
                <th scope="col">Branches</th>
                <th scope="col">Packages come from</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <th scope="row">Bioconductor</th>
                <td>
                  <code>{BASE_IMAGES.bioconductor}</code>
                </td>
                <td>
                  <code>{repositoryName(naming, "package", "bioconductor", "<package>")}</code>
                </td>
                <td class="nowrap">
                  {branchLabel("release", release)}
                  <br />
                  {branchLabel("devel", devel)}
                </td>
                <td>
                  Bioconductor container binaries where the version matches and CRAN binaries from Posit Public Package
                  Manager; other packages are built from source
                </td>
              </tr>
              <tr>
                <th scope="row">bioc2u</th>
                <td>
                  <code>{BASE_IMAGES.bioc2u}</code>
                </td>
                <td>
                  <code>{repositoryName(naming, "package", "bioc2u", "<package>")}</code>
                </td>
                <td class="nowrap">{bioc2uRelease ? branchLabel("release", release) : "None at the moment"}</td>
                <td>Ubuntu binary packages through apt where available, otherwise built from source</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p class="section__note">
          bioc2u has no devel base, so there are no bioc2u devel images. Repository names are the package name in
          lowercase.
        </p>
      </section>

      <section class="section wrap" aria-labelledby="tags-title">
        <header class="section__head">
          <h2 id="tags-title">Tags</h2>
          <p>Tags name a Bioconductor branch. Pin the versioned tag when you need a fixed release.</p>
        </header>
        <dl class="tags">
          <div class="tags__row">
            <dt>
              <code>{releaseTag}</code>
            </dt>
            <dd>
              Bioconductor {release ?? "release"}. Kept up to date while {release ?? "it"} is the current release, then
              left as last built. Also tagged <code>{releaseBranch}</code>.
            </dd>
          </div>
          <div class="tags__row">
            <dt>
              <code>release</code>
            </dt>
            <dd>The current Bioconductor release. Moves to the next version on release day.</dd>
          </div>
          <div class="tags__row">
            <dt>
              <code>devel</code>
            </dt>
            <dd>Bioconductor devel{devel ? ` (${devel})` : ""}. Packages here change daily and may not load together.</dd>
          </div>
        </dl>
      </section>

      <section class="section wrap" aria-labelledby="inside-title">
        <header class="section__head">
          <h2 id="inside-title">What is inside an image</h2>
          <p>
            Besides R and the packages, every image carries a build report in <code>{REPORT_DIR}</code>.
          </p>
        </header>
        <div class="inside">
          <ul class="files">
            {REPORT_FILES.map(({ file, body }) => (
              <li key={file} class="files__item">
                <code class="files__name">{file}</code>
                <span class="files__body">{body}</span>
              </li>
            ))}
          </ul>
          <div class="inside__try">
            <p>List what an image installed:</p>
            <Command
              command={`docker run --rm ${exampleRef} cat ${REPORT_DIR}/lock.tsv`}
              label="Copy the command that prints lock.tsv"
            />
            {(exampleState === "unavailable" || exampleState === "unknown") && (
              <p class="inside__status">
                <AvailabilityChip state={exampleState} />
                <span>
                  {exampleState === "unavailable"
                    ? `${exampleRef} is not public yet. The command works once it is.`
                    : `Whether ${exampleRef} is public could not be checked.`}
                </span>
              </p>
            )}
            <p>
              Image labels record the fingerprint, the spec, the branch and the base digest; read them with{" "}
              <code>docker inspect</code>.
            </p>
          </div>
        </div>
      </section>

      <section class="wrap">
        <div class="cta">
          <div class="cta__text">
            <h2>Need several packages in one image?</h2>
            <p>
              Pick packages from Bioconductor and CRAN, choose whether each brings its dependencies and suggested
              packages, and the image is built from your selection on the branches and bases you choose.
            </p>
            {closed && <p>Requests are not open yet. You can already plan a combination and see its image names.</p>}
          </div>
          <Link href="/request" class="btn btn--primary btn--large">
            <Icon name="plus" size={18} />
            Request a combination image
          </Link>
        </div>
      </section>
    </>
  );
}
