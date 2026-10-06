#!/usr/bin/env Rscript

## Package index of one Bioconductor branch: writes index-<branch>.json,
## deps-<branch>.json and names-<branch>.json to DIR and adds the branch to
## DIR/meta.json.
##
## Usage:
##   Rscript index.R --branch=release|devel --out=DIR [--bioc2u=true|false]
##                   [--bioc-version=X.Y]
##
##   --bioc2u        whether a bioc2u base exists for this version (default false)
##   --bioc-version  Bioconductor version (default BiocManager::version())

SCHEMA <- 1L
BRANCHES <- c("devel", "release")
CONTAINER_REPO <- "BioCcontainers"
CRAN_DB_URL <- "https://cloud.r-project.org/web/packages/packages.rds"
TITLE_WIDTH <- 120L
FLAG_UNRESOLVED <- 1L
FLAG_DEPRECATED <- 2L
STRONG_FIELDS <- c("Depends", "Imports", "LinkingTo")
ALL_BUT_DUPLICATES <- c("R_version", "OS_type", "subarch")

OPTION_PATTERNS <- c(
    branch = "^(release|devel)$",
    out = "^.+$",
    bioc2u = "^(true|false)$",
    "bioc-version" = "^[0-9]+[.][0-9]+$"
)

## ---------------------------------------------------------------- arguments

parse_args <- function(args) {
    pattern <- "^--([a-z0-9-]+)=(.*)$"
    keyed <- grepl(pattern, args)
    if (!all(keyed))
        stop("unrecognised argument(s): ", paste(args[!keyed], collapse = " "),
             call. = FALSE)
    keys <- sub(pattern, "\\1", args)
    values <- sub(pattern, "\\2", args)
    unknown <- setdiff(keys, names(OPTION_PATTERNS))
    if (length(unknown))
        stop("unknown option(s): --", paste(unknown, collapse = ", --"),
             call. = FALSE)
    if (anyDuplicated(keys))
        stop("option given more than once: --", keys[duplicated(keys)][1L],
             call. = FALSE)
    opts <- as.list(stats::setNames(values, keys))
    for (key in c("branch", "out"))
        if (is.null(opts[[key]]))
            stop("--", key, " is required", call. = FALSE)
    for (key in names(opts))
        if (!grepl(OPTION_PATTERNS[[key]], opts[[key]]))
            stop("invalid --", key, ": ", opts[[key]], call. = FALSE)
    list(
        branch = opts[["branch"]],
        out = opts[["out"]],
        bioc2u = identical(opts[["bioc2u"]], "true"),
        bioc_version = opts[["bioc-version"]]
    )
}

## ------------------------------------------------------------ repositories

bioc_repositories <- function(version = NULL) {
    if (is.null(version)) BiocManager::repositories()
    else BiocManager::repositories(version = version)
}

source_repos <- function(repos) setdiff(names(repos), CONTAINER_REPO)

repo_of <- function(repository, repos) {
    names(repos)[match(repository, contrib.url(repos, "source"))]
}

## Each db row is labelled with the repository it comes from. A container
## binary takes the first source repository (in `repos` order) listing the
## same package; NA when none does.
repo_labels <- function(db, listing, repos) {
    sources <- source_repos(repos)
    origin <- repo_of(db[, "Repository"], repos)
    listed_in <- repo_of(listing[, "Repository"], repos)
    in_source <- listed_in %in% sources
    by_position <- order(match(listed_in[in_source], names(repos)))
    listed_pkg <- listing[in_source, "Package"][by_position]
    listed_repo <- listed_in[in_source][by_position]
    fallback <- listed_repo[match(db[, "Package"], listed_pkg)]
    labels <- ifelse(origin %in% sources, origin, fallback)
    stats::setNames(labels, db[, "Package"])
}

check_listing <- function(listing, repos) {
    listed <- unique(repo_of(listing[, "Repository"], repos))
    empty <- setdiff(source_repos(repos), listed)
    if (length(empty))
        stop("no packages listed in: ", paste(empty, collapse = ", "),
             call. = FALSE)
    invisible(TRUE)
}

base_packages <- function() {
    unique(unname(installed.packages(priority = "base")[, "Package"]))
}

## ---------------------------------------------------------------- metadata

as_utf8 <- function(x) {
    x <- as.character(x)
    native <- !is.na(x) & Encoding(x) == "unknown"
    bytes <- x[native]
    Encoding(bytes) <- "UTF-8"
    invalid <- !validUTF8(bytes)
    bytes[invalid] <- iconv(bytes[invalid], from = "latin1", to = "UTF-8")
    x[native] <- bytes
    enc2utf8(x)
}

clean_title <- function(x, width = TITLE_WIDTH) {
    x <- as_utf8(x)
    x[is.na(x)] <- ""
    x <- trimws(gsub("[[:space:][:cntrl:]]+", " ", x))
    long <- nchar(x) > width
    x[long] <- trimws(substr(x[long], 1L, width), which = "right")
    x
}

metadata_frame <- function(package = character(), title = character(),
                           deprecated = logical(length(package))) {
    data.frame(Package = as.character(package), Title = as.character(title),
               Deprecated = as.logical(deprecated), stringsAsFactors = FALSE)
}

http_status <- function(url) {
    tryCatch(attr(curlGetHeaders(url), "status"), error = function(e) NA_integer_)
}

## Returns NULL when the server answers 404.
read_remote <- function(url, reader, attempts = 3L, wait = 5) {
    for (attempt in seq_len(attempts)) {
        result <- tryCatch(suppressWarnings(reader(url)), error = identity)
        if (!inherits(result, "error"))
            return(result)
        if (identical(as.integer(http_status(url)), 404L))
            return(NULL)
        if (attempt < attempts)
            Sys.sleep(wait * attempt)
    }
    stop("cannot read ", url, ": ", conditionMessage(result), call. = FALSE)
}

read_views <- function(repo_url, ...) {
    url <- paste0(sub("/+$", "", repo_url), "/VIEWS")
    fields <- c("Package", "Title", "PackageStatus")
    views <- read_remote(url, function(u) read.dcf(url(u), fields = fields), ...)
    if (is.null(views)) {
        message("no VIEWS at ", url, "; titles left empty")
        return(metadata_frame())
    }
    metadata_frame(views[, "Package"], views[, "Title"],
                   views[, "PackageStatus"] %in% "Deprecated")
}

read_cran_db <- function(url = CRAN_DB_URL, ...) {
    db <- read_remote(url, function(u) {
        con <- gzcon(url(u, open = "rb"))
        on.exit(close(con))
        readRDS(con)
    }, ...)
    if (is.null(db)) {
        message("no CRAN package database at ", url, "; titles left empty")
        return(metadata_frame())
    }
    metadata_frame(db[, "Package"], db[, "Title"])
}

package_metadata <- function(repos) {
    sources <- source_repos(repos)
    metadata <- lapply(sources, function(name) {
        if (identical(name, "CRAN")) read_cran_db()
        else if (startsWith(name, "BioC")) read_views(repos[[name]])
        else metadata_frame()
    })
    stats::setNames(metadata, sources)
}

## ------------------------------------------------------------------- index

## Titles and deprecation come from the metadata of the package's own
## repository; the first entry wins when a package is listed twice.
lookup_metadata <- function(metadata, labels, packages) {
    combined <- do.call(rbind, c(list(metadata_frame()), unname(metadata)))
    repo <- rep(names(metadata), vapply(metadata, nrow, integer(1L)))
    keys <- paste(repo, combined$Package, sep = "/")
    hit <- match(paste(labels, packages, sep = "/"), keys)
    list(title = clean_title(combined$Title[hit]),
         deprecated = combined$Deprecated[hit] %in% TRUE)
}

## 0-based positions in `packages` of each package's dependencies, without
## the package itself and names outside `packages`.
dep_indices <- function(deps, packages) {
    owner <- rep.int(seq_along(deps), lengths(deps))
    index <- match(unlist(deps, use.names = FALSE), packages, nomatch = 0L)
    keep <- index > 0L & index != owner
    by_owner <- split(index[keep] - 1L, factor(owner[keep], levels = seq_along(deps)))
    unname(lapply(by_owner, function(i) sort(unique(i))))
}

has_unknown <- function(deps, known) {
    owner <- rep.int(seq_along(deps), lengths(deps))
    unknown <- !(unlist(deps, use.names = FALSE) %in% known)
    seq_along(deps) %in% owner[unknown]
}

## `db` is the installable set (one row per package), `labels` its repository
## labels, `repo_names` the source repositories in index order and `metadata`
## the per-repository titles. Indices in the result are 0-based.
build_index <- function(db, labels, repo_names, metadata, base) {
    keep <- !is.na(labels)
    dropped <- sort(unname(db[!keep, "Package"]), method = "radix")
    db <- db[keep, , drop = FALSE]
    labels <- unname(labels[keep])
    by_name <- sort.list(db[, "Package"], method = "radix")
    db <- db[by_name, , drop = FALSE]
    labels <- labels[by_name]
    packages <- unname(db[, "Package"])

    strong <- tools::package_dependencies(packages, db = db, which = STRONG_FIELDS)
    suggests <- tools::package_dependencies(packages, db = db, which = "Suggests")
    strong <- unname(strong[packages])
    suggests <- unname(suggests[packages])

    unresolved <- has_unknown(strong, c(packages, base, "R"))
    info <- lookup_metadata(metadata, labels, packages)
    flags <- ifelse(unresolved, FLAG_UNRESOLVED, 0L) +
        ifelse(info$deprecated, FLAG_DEPRECATED, 0L)

    list(
        repos = repo_names,
        packages = data.frame(
            name = packages,
            version = unname(db[, "Version"]),
            repo = match(labels, repo_names) - 1L,
            title = info$title,
            flags = as.integer(flags),
            stringsAsFactors = FALSE
        ),
        strong = dep_indices(strong, packages),
        suggests = dep_indices(suggests, packages),
        dropped = dropped
    )
}

## --------------------------------------------------------------- documents

as_arrays <- function(x) lapply(unname(x), I)

index_document <- function(index, branch, bioc_version, generated) {
    list(
        schema = SCHEMA,
        branch = branch,
        bioc_version = bioc_version,
        generated = generated,
        repos = I(index$repos),
        packages = index$packages
    )
}

deps_document <- function(index) {
    list(
        schema = SCHEMA,
        strong = as_arrays(index$strong),
        suggests = as_arrays(index$suggests)
    )
}

names_document <- function(index, bioc_version, bioc2u) {
    list(
        schema = SCHEMA,
        bioc_version = bioc_version,
        bioc2u = bioc2u,
        names = I(index$packages$name)
    )
}

meta_document <- function(existing, branch, bioc_version, bioc2u, generated) {
    branches <- if (is.list(existing) && is.list(existing$branches))
        existing$branches else list()
    branches <- branches[intersect(names(branches), BRANCHES)]
    branches[[branch]] <- list(bioc_version = bioc_version, bioc2u = bioc2u)
    list(generated = generated, branches = branches[sort(names(branches))])
}

to_json <- function(x) {
    jsonlite::toJSON(x, auto_unbox = TRUE, digits = NA, dataframe = "values",
                     na = "null", null = "null")
}

write_json <- function(x, path) {
    partial <- paste0(path, ".partial")
    writeBin(c(charToRaw(enc2utf8(as.character(to_json(x)))), as.raw(0x0a)), partial)
    if (!file.rename(partial, path))
        stop("cannot write ", path, call. = FALSE)
    invisible(path)
}

read_meta <- function(path) {
    if (file.exists(path)) jsonlite::fromJSON(path, simplifyVector = FALSE)
}

utc_now <- function() format(Sys.time(), "%Y-%m-%dT%H:%M:%SZ", tz = "UTC")

## -------------------------------------------------------------------- main

summarise_index <- function(index) {
    pkgs <- index$packages
    per_repo <- table(factor(index$repos[pkgs$repo + 1L], levels = index$repos))
    message("packages: ", nrow(pkgs), " (",
            paste(names(per_repo), per_repo, sep = " ", collapse = ", "), ")")
    message("unresolvable strong dependency: ",
            sum(bitwAnd(pkgs$flags, FLAG_UNRESOLVED) > 0L),
            "; deprecated: ", sum(bitwAnd(pkgs$flags, FLAG_DEPRECATED) > 0L),
            "; without title: ", sum(!nzchar(pkgs$title)))
    if (length(index$dropped))
        message("not in any source repository, left out: ",
                paste(index$dropped, collapse = ", "))
}

main <- function(args = commandArgs(trailingOnly = TRUE)) {
    opts <- parse_args(args)
    options(warn = 1L, timeout = max(600, getOption("timeout")))
    if (!requireNamespace("BiocManager", quietly = TRUE))
        stop("R package BiocManager is not installed", call. = FALSE)

    repos <- bioc_repositories(opts$bioc_version)
    if (!requireNamespace("jsonlite", quietly = TRUE))
        utils::install.packages("jsonlite", repos = repos)
    bioc_version <- if (is.null(opts$bioc_version))
        as.character(BiocManager::version()) else opts$bioc_version
    message("Bioconductor ", bioc_version, " (", opts$branch, ") on ",
            R.version.string)
    message("repositories:\n  ",
            paste(names(repos), repos, sep = ": ", collapse = "\n  "))

    db <- available.packages(repos = repos, type = "source")
    listing <- available.packages(repos = repos, type = "source",
                                  filters = ALL_BUT_DUPLICATES)
    check_listing(listing, repos)

    index <- build_index(
        db = db,
        labels = repo_labels(db, listing, repos),
        repo_names = source_repos(repos),
        metadata = package_metadata(repos),
        base = base_packages()
    )
    summarise_index(index)

    dir.create(opts$out, recursive = TRUE, showWarnings = FALSE)
    generated <- utc_now()
    out <- function(name) file.path(opts$out, name)
    write_json(index_document(index, opts$branch, bioc_version, generated),
               out(sprintf("index-%s.json", opts$branch)))
    write_json(deps_document(index), out(sprintf("deps-%s.json", opts$branch)))
    write_json(names_document(index, bioc_version, opts$bioc2u),
               out(sprintf("names-%s.json", opts$branch)))
    write_json(meta_document(read_meta(out("meta.json")), opts$branch,
                             bioc_version, opts$bioc2u, generated),
               out("meta.json"))
    message("wrote ", opts$out)
}

if (sys.nframe() == 0L)
    main()
