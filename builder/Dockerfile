ARG BASE_IMAGE
FROM ${BASE_IMAGE}

ARG BASE_IMAGE
ARG BPC_SOURCE
ARG BPC_DESCRIPTION
ARG BPC_FINGERPRINT
ARG BPC_ID
ARG BPC_KIND
ARG BPC_SPEC
ARG BPC_BRANCH
ARG BPC_BIOC_VERSION
ARG BPC_VARIANT
ARG STRICT=1

LABEL org.opencontainers.image.source="${BPC_SOURCE}" \
      org.opencontainers.image.description="${BPC_DESCRIPTION}" \
      org.biocpkgcontainers.fingerprint="${BPC_FINGERPRINT}" \
      org.biocpkgcontainers.id="${BPC_ID}" \
      org.biocpkgcontainers.kind="${BPC_KIND}" \
      org.biocpkgcontainers.spec="${BPC_SPEC}" \
      org.biocpkgcontainers.branch="${BPC_BRANCH}" \
      org.biocpkgcontainers.bioc-version="${BPC_BIOC_VERSION}" \
      org.biocpkgcontainers.variant="${BPC_VARIANT}" \
      org.biocpkgcontainers.base="${BASE_IMAGE}"

COPY install.R sysreqs.sh holds.tsv lock.tsv spec.json /tmp/biocpkgcontainers/

RUN sh /tmp/biocpkgcontainers/sysreqs.sh /tmp/biocpkgcontainers/lock.tsv \
    && Rscript /tmp/biocpkgcontainers/install.R /tmp/biocpkgcontainers \
    && rm -rf /tmp/biocpkgcontainers /tmp/Rtmp* /tmp/downloaded_packages \
              /var/cache/apt/archives/*.deb /root/.cache
