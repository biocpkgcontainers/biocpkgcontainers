import type { ComponentChildren } from "preact";
import { configResource } from "../api";
import { dataOf, useResource } from "../hooks";
import { LINKS } from "../lib/project";
import { requestsOpen } from "../lib/requests";
import { Link, type Route } from "../router";
import { ExternalLink } from "./Controls";
import { Mark } from "./Mark";

function NavLink({ href, current, children }: { href: string; current: boolean; children: ComponentChildren }) {
  return (
    <Link href={href} class="nav__link" aria-current={current ? "page" : undefined}>
      {children}
    </Link>
  );
}

function PreviewNotice() {
  const config = dataOf(useResource(configResource()));
  return (
    <div class="preview-bar">
      <p class="wrap preview-bar__text">
        <strong>Preview.</strong> Images are published in stages, so not all of them can be pulled yet; each image on
        this site says whether it is available.
        {config !== null && !requestsOpen(config) && " Combination requests are not open yet."}
      </p>
    </div>
  );
}

export function Header({ route }: { route: Route }) {
  return (
    <header class="site-header">
      <div class="wrap site-header__inner">
        <Link href="/" class="brand" aria-label="biocpkgcontainers home">
          <Mark size={28} />
          <span class="brand__name">biocpkgcontainers</span>
        </Link>
        <nav class="nav" aria-label="Main">
          <NavLink href="/" current={route.name === "home"}>
            Images
          </NavLink>
          <NavLink href="/request" current={route.name === "request"}>
            Request
          </NavLink>
          <ExternalLink href={LINKS.builder} class="nav__link nav__link--external">
            Source
          </ExternalLink>
        </nav>
      </div>
      <PreviewNotice />
    </header>
  );
}

export function Footer() {
  return (
    <footer class="site-footer">
      <div class="wrap site-footer__inner">
        <div class="site-footer__about">
          <p class="brand brand--small">
            <Mark size={22} />
            <span class="brand__name">biocpkgcontainers</span>
          </p>
          <p class="site-footer__note">
            Container images for Bioconductor packages, built in public GitHub Actions workflows from the Bioconductor
            and CRAN repositories.
          </p>
        </div>
        <nav class="site-footer__links" aria-label="Source code">
          <p class="site-footer__heading">Source code</p>
          <ul>
            <li>
              <ExternalLink href={LINKS.builder}>Builder and site</ExternalLink>
            </li>
            <li>
              <ExternalLink href={LINKS.combos}>Combination requests</ExternalLink>
            </li>
            <li>
              <ExternalLink href={`${LINKS.builder}/actions`}>Build runs</ExternalLink>
            </li>
          </ul>
        </nav>
      </div>
    </footer>
  );
}
