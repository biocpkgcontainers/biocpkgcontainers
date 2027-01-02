#!/usr/bin/env Rscript
#
# Install the packages of a lock and verify them.
#
#   Rscript install.R <context dir>
#
# The context directory holds lock.tsv (package, version), holds.tsv and spec.json.
# STRICT=0 keeps the image when packages are missing or fail to load.

DEFAULT_REPORT_DIR <- "/usr/local/share/biocpkgcontainers"
CRAN_ARCHIVE <- "https://cloud.r-project.org/src/contrib/Archive"
DOWNLOAD_ATTEMPTS <- 3L
## These pass a pointer as an integer in C, which GCC rejects since version 14.
INT_CONVERSION_PACKAGES <- "metahdep"

read_lock <- function(path) {
    lock <- utils::read.delim(path, colClasses = "character", na.strings = character())
    if (!identical(names(lock), c("package", "version")))
        stop(path, " must have the columns package and version")
    lock
}

## Packages of the lock that resolve.R kept back, with the checksum of their source.
held_packages <- function(lock, path) {
    holds <- utils::read.delim(path, colClasses = "character", na.strings = character())
    held <- paste(holds$package, holds$version) %in% paste(lock$package, lock$version)
    unique(holds[held, c("package", "version", "sha256")])
}

fetch_archived <- function(package, version, dir) {
    file <- sprintf("%s_%s.tar.gz", package, version)
    dest <- file.path(dir, file)
    url <- paste(CRAN_ARCHIVE, package, file, sep = "/")
    for (attempt in seq_len(DOWNLOAD_ATTEMPTS)) {
        status <- try(utils::download.file(url, dest, mode = "wb", quiet = TRUE), silent = TRUE)
        if (identical(as.integer(status), 0L))
            return(dest)
        Sys.sleep(10 * attempt)
    }
    stop("cannot download ", url)
}

## A local repository of the held packages, and a filter that hides their other versions.
use_held <- function(held, fetch = fetch_archived) {
    if (!nrow(held))
        return(character())
    message("held back: ", paste(held$package, held$version, collapse = ", "))
    root <- file.path(tempdir(), "held")
    contrib <- utils::contrib.url(root, "source")
    dir.create(contrib, recursive = TRUE, showWarnings = FALSE)
    for (i in seq_len(nrow(held))) {
        path <- fetch(held$package[[i]], held$version[[i]], contrib)
        if (!identical(unname(tools::sha256sum(path)), held$sha256[[i]]))
            stop("unexpected checksum of ", basename(path))
    }
    tools::write_PACKAGES(contrib, type = "source")
    only_held <- function(db) {
        row <- match(db[, "Package"], held$package)
        db[is.na(row) | db[, "Version"] == held$version[row], , drop = FALSE]
    }
    options(available_packages_filters = list("R_version", "OS_type", "subarch", only_held, "duplicates"))
    paste0("file://", normalizePath(root))
}

## Compiles every package of a lock that needs it with the flag that turns the error
## into a warning. The flag is set in a user Makevars file outside the image.
allow_int_conversion <- function(lock) {
    if (!any(INT_CONVERSION_PACKAGES %in% lock$package))
        return(invisible(FALSE))
    makevars <- file.path(tempdir(), "Makevars")
    writeLines("CFLAGS += -Wno-error=int-conversion", makevars)
    Sys.setenv(R_MAKEVARS_USER = makevars)
    invisible(TRUE)
}

## jsonlite is not part of every base image; a missing copy goes to a temporary library.
ensure_jsonlite <- function(repos) {
    if (requireNamespace("jsonlite", quietly = TRUE))
        return(invisible())
    lib <- file.path(tempdir(), "jsonlite")
    dir.create(lib, showWarnings = FALSE)
    utils::install.packages("jsonlite", lib = lib, repos = repos, quiet = TRUE)
    loadNamespace("jsonlite", lib.loc = lib)
    invisible()
}

read_spec_entries <- function(path) {
    jsonlite::fromJSON(path, simplifyVector = FALSE)$packages
}

## Installed version of every package, from the first library path that has it.
installed_versions <- function() {
    ip <- utils::installed.packages(fields = character())
    ip <- ip[!duplicated(ip[, "Package"]), , drop = FALSE]
    stats::setNames(ip[, "Version"], ip[, "Package"])
}

## Lock packages that are not installed, or installed at a lower version. Held packages
## are also replaced when they are installed at a higher version.
todo_packages <- function(lock, installed, held = character()) {
    have <- unname(installed[lock$package])
    older <- vapply(seq_along(have), function(i) {
        !is.na(have[[i]]) && utils::compareVersion(have[[i]], lock$version[[i]]) < 0
    }, logical(1L))
    newer <- lock$package %in% held & !is.na(have) & have != lock$version
    lock$package[is.na(have) | older | newer]
}

missing_packages <- function(lock, installed) {
    lock$package[!lock$package %in% names(installed)]
}

install <- function(packages, site_repository = character()) {
    try(BiocManager::install(packages, site_repository = site_repository, dependencies = FALSE, update = FALSE,
                             ask = FALSE, force = TRUE))
}

install_lock <- function(lock, held) {
    todo <- todo_packages(lock, installed_versions(), held$package)
    message(sprintf("installing %d of %d packages", length(todo), nrow(lock)))
    if (!length(todo))
        return(invisible())
    site_repository <- use_held(held)
    install(todo, site_repository)
    retry <- missing_packages(lock, installed_versions())
    if (length(retry)) {
        message("retrying ", paste(retry, collapse = ", "))
        ## One call, so that dependencies are installed before the packages that need them.
        install(retry, site_repository)
    }
}

## Packages of deps = true entries that fail to load in a fresh R session.
load_failures <- function(entries, rscript = file.path(R.home("bin"), "Rscript")) {
    packages <- vapply(Filter(function(e) isTRUE(e$deps), entries),
                       function(e) e$name, character(1L))
    failed <- vapply(packages, function(p) {
        expr <- sprintf("quit(status = !requireNamespace(%s, quietly = TRUE))", deparse(p))
        status <- system2(rscript, c("-e", shQuote(expr)))
        !identical(status, 0L)
    }, logical(1L))
    packages[failed]
}

write_reports <- function(report_dir, context, lock, installed, missing, failures) {
    dir.create(report_dir, recursive = TRUE, showWarnings = FALSE)
    file.copy(file.path(context, c("spec.json", "lock.tsv")), report_dir, overwrite = TRUE)
    present <- lock$package[lock$package %in% names(installed)]
    utils::write.table(data.frame(package = present, version = unname(installed[present])),
                       file.path(report_dir, "installed.tsv"),
                       sep = "\t", quote = FALSE, row.names = FALSE)
    writeLines(missing, file.path(report_dir, "missing.txt"))
    writeLines(failures, file.path(report_dir, "load-failures.txt"))
}

configure <- function() {
    cores <- parallel::detectCores()
    options(Ncpus = if (is.na(cores)) 1L else cores,
            timeout = max(3600, getOption("timeout")),
            repos = BiocManager::repositories(),
            warn = 1L)
    message(sprintf("R %s, Bioconductor %s", as.character(getRversion()),
                    as.character(BiocManager::version())))
}

main <- function(args = commandArgs(trailingOnly = TRUE)) {
    if (length(args) != 1L)
        stop("usage: install.R <context dir>")
    context <- args[[1L]]
    strict <- !identical(Sys.getenv("STRICT", "1"), "0")
    report_dir <- Sys.getenv("REPORT_DIR", DEFAULT_REPORT_DIR)

    configure()
    ensure_jsonlite(getOption("repos"))
    lock <- read_lock(file.path(context, "lock.tsv"))
    entries <- read_spec_entries(file.path(context, "spec.json"))

    allow_int_conversion(lock)
    install_lock(lock, held_packages(lock, file.path(context, "holds.tsv")))
    installed <- installed_versions()
    missing <- missing_packages(lock, installed)
    failures <- load_failures(entries)
    write_reports(report_dir, context, lock, installed, missing, failures)

    message(sprintf("installed %d of %d packages", nrow(lock) - length(missing), nrow(lock)))
    if (length(missing))
        message("missing: ", paste(missing, collapse = ", "))
    if (length(failures))
        message("failed to load: ", paste(failures, collapse = ", "))
    if (strict && (length(missing) || length(failures)))
        return(1L)
    0L
}

if (sys.nframe() == 0L) {
    status <- tryCatch(main(), error = function(e) {
        message("install.R: ", conditionMessage(e))
        1L
    })
    quit(save = "no", status = status)
}
