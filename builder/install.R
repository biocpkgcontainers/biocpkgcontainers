#!/usr/bin/env Rscript
#
# Install the packages of a lock and verify them.
#
#   Rscript install.R <context dir>
#
# The context directory holds lock.tsv (package, version) and spec.json.
# STRICT=0 keeps the image when packages are missing or fail to load.

DEFAULT_REPORT_DIR <- "/usr/local/share/biocpkgcontainers"

read_lock <- function(path) {
    lock <- utils::read.delim(path, colClasses = "character", na.strings = character())
    if (!identical(names(lock), c("package", "version")))
        stop(path, " must have the columns package and version")
    lock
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

## Lock packages that are not installed, or installed at a lower version.
todo_packages <- function(lock, installed) {
    have <- unname(installed[lock$package])
    older <- vapply(seq_along(have), function(i) {
        !is.na(have[[i]]) && utils::compareVersion(have[[i]], lock$version[[i]]) < 0
    }, logical(1L))
    lock$package[is.na(have) | older]
}

missing_packages <- function(lock, installed) {
    lock$package[!lock$package %in% names(installed)]
}

install <- function(packages) {
    try(BiocManager::install(packages, dependencies = FALSE, update = FALSE,
                             ask = FALSE, force = TRUE))
}

install_lock <- function(lock) {
    todo <- todo_packages(lock, installed_versions())
    message(sprintf("installing %d of %d packages", length(todo), nrow(lock)))
    if (!length(todo))
        return(invisible())
    install(todo)
    retry <- missing_packages(lock, installed_versions())
    if (length(retry)) {
        message("retrying ", paste(retry, collapse = ", "))
        ## One call, so that dependencies are installed before the packages that need them.
        install(retry)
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

    install_lock(lock)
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
