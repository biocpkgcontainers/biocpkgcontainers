#!/usr/bin/env Rscript
#
# Resolve package specs to install locks against the repositories of the
# running R installation.
#
#   Rscript resolve.R --in=items.json --out=locks.json [--max-install=2500]
#   Rscript resolve.R --list=BioCsoft[,BioCexp] --out=packages.json

NAME_RE <- "^[A-Za-z][A-Za-z0-9.]*[A-Za-z0-9]$"
DEFAULT_MAX_INSTALL <- 2500L
APT_CHUNK <- 500L

item_error <- function(fmt, ...) {
    stop(structure(class = c("item_error", "error", "condition"),
                   list(message = sprintf(fmt, ...), call = NULL)))
}

parse_args <- function(args) {
    ok <- grepl("^--[a-z-]+=", args)
    if (!all(ok))
        stop("unexpected argument: ", args[!ok][[1L]])
    keys <- sub("^--([a-z-]+)=.*$", "\\1", args)
    values <- sub("^--[a-z-]+=", "", args)
    known <- c("in", "out", "max-install", "list")
    if (!all(keys %in% known))
        stop("unknown option: --", keys[!keys %in% known][[1L]])
    as.list(stats::setNames(values, keys))
}

max_install_option <- function(value) {
    if (is.null(value))
        return(DEFAULT_MAX_INSTALL)
    n <- suppressWarnings(as.integer(value))
    if (is.na(n) || n < 1L || !grepl("^[0-9]+$", value))
        stop("--max-install must be a positive integer")
    n
}

## Repository name of every package in db, from the contrib URL it was listed in.
repo_names <- function(db, repos) {
    urls <- sub("/+$", "", unname(repos))
    repository <- sub("/+$", "", db[, "Repository"])
    out <- stats::setNames(rep("", nrow(db)), db[, "Package"])
    for (i in order(nchar(urls))) {
        hit <- repository == urls[[i]] | startsWith(repository, paste0(urls[[i]], "/"))
        out[hit] <- names(repos)[[i]]
    }
    out
}

base_packages <- function() {
    rownames(utils::installed.packages(priority = "base"))
}

is_flag <- function(x) isTRUE(x) || isFALSE(x)

spec_entries <- function(spec) {
    packages <- spec$packages
    if (!is.list(packages) || !length(packages))
        item_error("spec has no packages")
    lapply(packages, function(p) {
        if (!is.list(p))
            item_error("invalid package entry in spec")
        name <- p$name
        if (!is.character(name) || length(name) != 1L || !grepl(NAME_RE, name))
            item_error("invalid package name in spec")
        if (!is_flag(p$deps) || !is_flag(p$suggests))
            item_error("deps and suggests of %s must be true or false", name)
        list(name = name, deps = p$deps, suggests = p$suggests)
    })
}

## Lookups shared by all items of one run. Row numbers are kept in an
## environment because matching against the full db row names per item is slow.
new_cache <- function(db) {
    rows <- new.env(parent = emptyenv(), size = nrow(db))
    list2env(as.list(stats::setNames(seq_len(nrow(db)), rownames(db))), envir = rows)
    list(rows = rows,
         strong = new.env(parent = emptyenv()),
         direct = new.env(parent = emptyenv()),
         suggests = new.env(parent = emptyenv()))
}

db_rows <- function(packages, cache) {
    rows <- mget(as.character(packages), envir = cache$rows, ifnotfound = list(NA_integer_))
    as.integer(unlist(rows, use.names = FALSE))
}

in_db <- function(packages, cache) !is.na(db_rows(packages, cache))

## Dependency lists computed once per package across all items. Each call to
## tools::package_dependencies() parses the whole db, so misses are computed together.
memoised <- function(packages, env, compute) {
    packages <- unique(as.character(packages))
    todo <- packages[!vapply(packages, exists, logical(1L), envir = env, inherits = FALSE)]
    if (length(todo)) {
        found <- compute(todo)
        for (p in todo)
            assign(p, as.character(found[[p]]), envir = env)
    }
    mget(packages, envir = env)
}

strong_closures <- function(packages, db, cache) {
    memoised(packages, cache$strong, function(p)
        tools::package_dependencies(p, db, which = "strong", recursive = TRUE))
}

direct_dependencies <- function(packages, db, cache) {
    memoised(packages, cache$direct, function(p)
        tools::package_dependencies(p, db, which = "strong"))
}

suggests_of <- function(packages, db, cache) {
    memoised(packages, cache$suggests, function(p)
        tools::package_dependencies(p, db, which = "Suggests"))
}

direct_parent <- function(missing, root, closure, db) {
    candidates <- intersect(c(root, closure), rownames(db))
    direct <- tools::package_dependencies(candidates, db, which = "strong")
    for (p in candidates)
        if (missing %in% direct[[p]])
            return(p)
    root
}

## Packages a spec selects directly, the roots whose strong closure it needs,
## the entries without their dependencies, and suggested packages missing from db.
expand_entries <- function(entries, db, base_pkgs, cache) {
    selected <- character()
    roots <- character()
    bare <- character()
    dropped <- character()
    for (e in entries) {
        if (!in_db(e$name, cache))
            item_error("unknown package %s", e$name)
        selected <- c(selected, e$name)
        if (e$deps)
            roots <- c(roots, e$name)
        else
            bare <- c(bare, e$name)
        if (e$suggests) {
            suggested <- setdiff(suggests_of(e$name, db, cache)[[1L]], base_pkgs)
            available <- in_db(suggested, cache)
            selected <- c(selected, suggested[available])
            roots <- c(roots, suggested[available])
            dropped <- c(dropped, suggested[!available])
        }
    }
    list(selected = selected, roots = roots, bare = bare, dropped = dropped)
}

empty_lock <- function() {
    data.frame(package = character(), version = character(), repo = character(),
               needs_compilation = logical(), stringsAsFactors = FALSE)
}

lock_frame <- function(packages, db, repo_of, cache) {
    rows <- db_rows(packages, cache)
    data.frame(package = packages,
               version = unname(db[rows, "Version"]),
               repo = repo_of[rows],
               needs_compilation = unname(db[rows, "NeedsCompilation"]) %in% "yes",
               stringsAsFactors = FALSE)
}

HOLD_COLUMNS <- c("package", "version", "sha256", "used_by", "used_by_version", "requires")
NO_HOLDS <- as.data.frame(stats::setNames(rep(list(character()), length(HOLD_COLUMNS)), HOLD_COLUMNS))

## CRAN versions to keep back while a package does not build with the current one:
## package, version, sha256 of its source, the package and version that need it, and
## the packages that the held version needs and the current one does not.
read_holds <- function(path) {
    holds <- utils::read.delim(path, colClasses = "character", na.strings = character())
    if (!identical(names(holds), HOLD_COLUMNS))
        stop(path, " has unexpected columns")
    holds
}

## Highest version of a package that others in db ask for, or NA.
required_version <- function(package, users, db) {
    fields <- as.vector(db[users, c("Depends", "Imports", "LinkingTo")])
    fields <- fields[!is.na(fields)]
    pattern <- sprintf("(?:^|,)\\s*%s\\s*\\(>=\\s*([0-9.-]+)\\s*\\)",
                       gsub(".", "\\.", package, fixed = TRUE))
    found <- regmatches(fields, regexec(pattern, fields, perl = TRUE))
    versions <- vapply(found[lengths(found) == 2L], `[[`, character(1L), 2L)
    if (!length(versions))
        return(NA_character_)
    as.character(max(package_version(versions)))
}

## Holds that apply to a set of packages, at most one per held package. A hold ends
## when the package that needs it gets a new version. It does not apply when a package
## asks for a later version than the held one, or when a package it requires is missing.
## What the current version of another held package asks for does not count.
active_holds <- function(packages, holds, db) {
    rows <- match(holds$used_by, rownames(db))
    active <- holds$package %in% packages & holds$used_by %in% packages &
        db[rows, "Version"] == holds$used_by_version
    holds <- holds[which(active), , drop = FALSE]
    holds <- holds[!duplicated(holds$package), , drop = FALSE]
    repeat {
        users <- setdiff(packages, holds$package)
        keep <- vapply(seq_len(nrow(holds)), function(i) {
            version <- holds$version[[i]]
            required <- required_version(holds$package[[i]], users, db)
            requires <- strsplit(holds$requires[[i]], " ", fixed = TRUE)[[1L]]
            utils::compareVersion(db[holds$package[[i]], "Version"], version) > 0 &&
                (is.na(required) || utils::compareVersion(required, version) <= 0) &&
                all(requires %in% c(rownames(db), base_packages()))
        }, logical(1L))
        if (all(keep))
            return(holds)
        holds <- holds[keep, , drop = FALSE]
    }
}

resolve_spec <- function(spec, db, base_pkgs, repo_of, max_install, cache, installed, holds = NO_HOLDS) {
    expanded <- expand_entries(spec_entries(spec), db, base_pkgs, cache)
    closures <- strong_closures(expanded$roots, db, cache)
    needed <- unique(c(expanded$selected, unlist(closures, use.names = FALSE)))
    needed <- needed[!needed %in% base_pkgs]
    held <- active_holds(needed[in_db(needed, cache)], holds, db)
    required <- unlist(strsplit(held$requires, " ", fixed = TRUE))
    if (length(required)) {
        closures <- c(closures, strong_closures(setdiff(required, names(closures)), db, cache))
        needed <- setdiff(union(needed, c(required, unlist(closures[required], use.names = FALSE))), base_pkgs)
    }
    missing <- needed[!in_db(needed, cache)]
    if (length(missing)) {
        root <- Find(function(r) missing[[1L]] %in% closures[[r]], names(closures))
        item_error("unresolvable dependency %s of %s", missing[[1L]],
                   direct_parent(missing[[1L]], root, closures[[root]], db))
    }
    ## R CMD INSTALL refuses a source package whose strong dependencies are absent.
    present <- c(needed, installed)
    for (p in expanded$bare) {
        unmet <- setdiff(direct_dependencies(p, db, cache)[[1L]], present)
        if (length(unmet))
            item_error("dependencies of %s are off, but it needs %s, which is not in the base image",
                       p, unmet[[1L]])
    }
    if (length(needed) > max_install)
        item_error("%d packages to install, more than the limit of %d",
                   length(needed), max_install)
    lock <- lock_frame(sort(needed, method = "radix"), db, repo_of, cache)
    lock$version[match(held$package, lock$package)] <- held$version
    list(lock = lock,
         dropped = sort(unique(expanded$dropped), method = "radix"))
}

## Fills the caches for every valid item with two passes over db.
prefetch <- function(items, db, base_pkgs, cache) {
    valid <- function(f) function(item) tryCatch(f(item), item_error = function(e) NULL)
    entries <- unlist(lapply(items, valid(function(item) spec_entries(item$spec))),
                      recursive = FALSE)
    suggesting <- unique(unlist(lapply(entries, function(e) if (e$suggests) e$name)))
    suggests_of(suggesting[in_db(suggesting, cache)], db, cache)
    expanded <- lapply(items, valid(function(item)
        expand_entries(spec_entries(item$spec), db, base_pkgs, cache)))
    strong_closures(unlist(lapply(expanded, `[[`, "roots")), db, cache)
    direct_dependencies(unlist(lapply(expanded, `[[`, "bare")), db, cache)
    invisible()
}

## Resolves every item; repo_of maps each package of db to its repository name and
## installed lists the packages of the base image.
resolve_items <- function(items, db, base_pkgs, repo_of,
                          max_install = DEFAULT_MAX_INSTALL, installed = base_pkgs,
                          holds = NO_HOLDS) {
    keys <- vapply(items, function(i) i$key, character(1L))
    if (anyDuplicated(keys))
        stop("duplicate item key: ", keys[anyDuplicated(keys)])
    cache <- new_cache(db)
    repo_of <- unname(repo_of[rownames(db)])
    prefetch(items, db, base_pkgs, cache)
    results <- lapply(items, function(item) {
        tryCatch({
            r <- resolve_spec(item$spec, db, base_pkgs, repo_of, max_install, cache,
                              union(base_pkgs, installed), holds)
            list(ok = TRUE, error = NULL, lock = r$lock, dropped = r$dropped)
        }, item_error = function(e) {
            list(ok = FALSE, error = conditionMessage(e), lock = empty_lock(),
                 dropped = character())
        })
    })
    stats::setNames(results, keys)
}

## Candidate versions of the bioc2u/r2u binary packages, keyed by Debian package name.
apt_candidates <- function(debs) {
    out <- character()
    for (chunk in split(debs, ceiling(seq_along(debs) / APT_CHUNK))) {
        lines <- suppressWarnings(system2("apt-cache", c("policy", shQuote(chunk)),
                                          stdout = TRUE, stderr = FALSE))
        out <- c(out, parse_apt_policy(lines))
    }
    out
}

parse_apt_policy <- function(lines) {
    out <- character()
    current <- NA_character_
    for (line in lines) {
        if (grepl("^[^[:space:]]+:$", line)) {
            current <- sub(":$", "", line)
        } else if (!is.na(current) && grepl("^[[:space:]]+Candidate:", line)) {
            candidate <- trimws(sub("^[[:space:]]+Candidate:", "", line))
            out[[current]] <- if (identical(candidate, "(none)")) "" else candidate
        }
    }
    out
}

## Debian package names to try for each package, preferred first.
apt_names <- function(package, repo) {
    cran <- paste0("r-cran-", tolower(package))
    bioc <- paste0("r-bioc-", tolower(package))
    is_cran <- repo %in% "CRAN"
    cbind(ifelse(is_cran, cran, bioc), ifelse(is_cran, bioc, cran))
}

apt_versions <- function(lock, candidates) {
    debs <- apt_names(lock$package, lock$repo)
    lookup <- function(names) {
        found <- unname(candidates[names])
        found[is.na(found)] <- ""
        found
    }
    out <- lookup(debs[, 2L])
    first <- lookup(debs[, 1L])
    out[nzchar(first)] <- first[nzchar(first)]
    out
}

add_apt_versions <- function(results, candidates_of = apt_candidates) {
    locks <- lapply(results, `[[`, "lock")
    debs <- unique(as.vector(do.call(rbind, lapply(locks, function(l) apt_names(l$package, l$repo)))))
    candidates <- if (length(debs)) candidates_of(sort(debs, method = "radix")) else character()
    lapply(results, function(result) {
        result$lock$apt <- apt_versions(result$lock, candidates)
        result
    })
}

script_dir <- function() {
    dirname(sub("^--file=", "", grep("^--file=", commandArgs(FALSE), value = TRUE)[[1L]]))
}

uses_apt <- function() {
    "bspm" %in% rownames(utils::installed.packages()) && nzchar(Sys.which("apt-cache"))
}

refresh_apt <- function() {
    status <- system2("apt-get", c("update", "-qq"), stdout = FALSE)
    if (!identical(status, 0L))
        warning("apt-get update failed with status ", status, call. = FALSE)
}

list_packages <- function(repos, wanted) {
    if (!length(wanted))
        stop("--list needs at least one repository name")
    unknown <- setdiff(wanted, names(repos))
    if (length(unknown))
        stop("unknown repository: ", unknown[[1L]])
    db <- utils::available.packages(repos = repos[wanted])
    rows <- order(rownames(db), method = "radix")
    data.frame(package = rownames(db)[rows], version = unname(db[rows, "Version"]),
               stringsAsFactors = FALSE)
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

read_items <- function(path) {
    items <- jsonlite::fromJSON(path, simplifyVector = FALSE)$items
    if (!is.list(items))
        stop(path, " has no items list")
    for (item in items)
        if (!is.character(item$key) || length(item$key) != 1L || !is.list(item$spec))
            stop(path, " has an item without a key and a spec")
    items
}

write_json <- function(x, path) {
    text <- jsonlite::toJSON(x, auto_unbox = TRUE, null = "null", digits = NA)
    writeLines(text, path, useBytes = TRUE)
}

as_json_items <- function(results) {
    if (!length(results))
        return(structure(list(), names = character()))
    lapply(results, function(r) {
        r$dropped <- as.list(r$dropped)
        r
    })
}

main <- function(args = commandArgs(trailingOnly = TRUE)) {
    opts <- parse_args(args)
    if (is.null(opts$out))
        stop("--out is required")
    repos <- BiocManager::repositories()
    bioc_version <- as.character(BiocManager::version())
    ensure_jsonlite(repos)

    if (!is.null(opts$list)) {
        wanted <- strsplit(opts$list, ",", fixed = TRUE)[[1L]]
        write_json(list(bioc_version = bioc_version,
                        packages = list_packages(repos, wanted)), opts$out)
        return(invisible())
    }
    if (is.null(opts[["in"]]))
        stop("--in or --list is required")

    items <- read_items(opts[["in"]])
    max_install <- max_install_option(opts[["max-install"]])
    db <- utils::available.packages(repos = repos)
    apt <- uses_apt()
    ## Debian binaries are installed at their candidate version only.
    holds <- if (apt) NO_HOLDS else read_holds(file.path(script_dir(), "holds.tsv"))
    results <- resolve_items(items, db, base_packages(), repo_names(db, repos), max_install,
                             rownames(utils::installed.packages()), holds)
    if (apt) {
        refresh_apt()
        results <- add_apt_versions(results)
    }
    write_json(list(r_version = as.character(getRversion()),
                    bioc_version = bioc_version,
                    repos = as.list(repos),
                    items = as_json_items(results)), opts$out)
    failed <- sum(!vapply(results, `[[`, logical(1L), "ok"))
    message(sprintf("resolved %d items, %d with errors", length(results), failed))
    invisible()
}

if (sys.nframe() == 0L) {
    status <- tryCatch({
        main()
        0L
    }, error = function(e) {
        message("resolve.R: ", conditionMessage(e))
        1L
    })
    quit(save = "no", status = status)
}
