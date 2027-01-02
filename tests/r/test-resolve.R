## Offline tests for builder/resolve.R.

locate_builder_file <- function(name) {
    file_arg <- sub("^--file=", "", grep("^--file=", commandArgs(FALSE), value = TRUE))
    candidates <- c(
        if (length(file_arg)) file.path(dirname(file_arg[1L]), "..", "..", "builder", name),
        file.path(getwd(), "builder", name)
    )
    found <- candidates[file.exists(candidates)]
    if (!length(found))
        stop("cannot find builder/", name)
    normalizePath(found[1L])
}

rs <- new.env()
source(locate_builder_file("resolve.R"), local = rs)

REPOS <- c(
    BioCcontainers = "https://bioconductor.org/packages/3.23/container-binaries/bioconductor_docker",
    BioCsoft = "https://bioconductor.org/packages/3.23/bioc",
    CRAN = "https://p3m.dev/cran/__linux__/noble/latest"
)
BASE <- c("base", "methods", "stats", "tools", "utils")

fake_db <- function() {
    rows <- list(
        list("Aa", "1.0", "R (>= 4.0), methods, Bb", "Cc", "Dd", "Ee, Ff, Missing1, tools", "yes", "BioCsoft"),
        list("Bb", "2.1", NA, "stats, Cc", NA, NA, "no", "BioCsoft"),
        list("Cc", "0.3-1", NA, NA, NA, NA, "yes", "CRAN"),
        list("Dd", "1.2", NA, NA, NA, NA, NA, "CRAN"),
        list("Ee", "3.0", NA, "Gg", NA, "Hh", "no", "BioCsoft"),
        list("Ff", "1.0", NA, NA, NA, NA, "no", "CRAN"),
        list("Gg", "1.0", NA, NA, NA, NA, "no", "CRAN"),
        list("Hh", "1.0", NA, NA, NA, NA, "no", "CRAN"),
        list("Broken", "1.0", NA, "Gone", NA, NA, "no", "BioCsoft"),
        list("UsesBroken", "1.0", "Broken", NA, NA, NA, "no", "BioCsoft"),
        list("SugBroken", "1.0", NA, NA, NA, "Broken", "no", "BioCsoft"),
        list("Big", "1.0", NA, "Aa, Ee", NA, NA, "no", "BioCsoft"),
        list("Bin", "1.0", NA, "Cc", NA, NA, "yes", "BioCcontainers"),
        list("zeta", "1.0", NA, NA, NA, NA, "no", "CRAN"),
        list("Zeta.two", "1.0", NA, NA, NA, NA, "no", "CRAN")
    )
    cols <- c("Package", "Version", "Depends", "Imports", "LinkingTo", "Suggests",
              "NeedsCompilation", "Repository")
    db <- do.call(rbind, lapply(rows, function(r) unlist(lapply(r, as.character))))
    colnames(db) <- cols
    db[, "Repository"] <- paste0(REPOS[db[, "Repository"]], "/src/contrib")
    rownames(db) <- db[, "Package"]
    db
}

DB <- fake_db()
REPO_OF <- rs$repo_names(DB, REPOS)

item <- function(key, ...) {
    entries <- list(...)
    list(key = key, spec = list(schema = 1L, packages = lapply(entries, function(e)
        list(name = e[[1L]], deps = e[[2L]], suggests = e[[3L]]))))
}

resolve <- function(..., max_install = 2500L, installed = BASE) {
    rs$resolve_items(list(...), DB, BASE, REPO_OF, max_install, installed)
}

lock_names <- function(result) result$lock$package

## Dependencies on: strong closure, without base packages or R.
r <- resolve(item("a", list("Aa", TRUE, FALSE)))$a
stopifnot(isTRUE(r$ok), is.null(r$error))
stopifnot(identical(lock_names(r), c("Aa", "Bb", "Cc", "Dd")))
stopifnot(identical(r$dropped, character()))

## Dependencies off: only the package itself, when its strong dependencies are
## installed in the base image or selected by other entries.
r <- resolve(item("a", list("Aa", FALSE, FALSE)), installed = c(BASE, "Bb", "Cc", "Dd"))$a
stopifnot(isTRUE(r$ok), identical(lock_names(r), "Aa"))
r <- resolve(item("a", list("Aa", FALSE, FALSE), list("Bb", TRUE, FALSE), list("Dd", FALSE, FALSE)))$a
stopifnot(isTRUE(r$ok), identical(lock_names(r), c("Aa", "Bb", "Cc", "Dd")))
r <- resolve(item("a", list("Aa", FALSE, FALSE)), installed = c(BASE, "Bb", "Cc"))$a
stopifnot(isFALSE(r$ok), identical(r$error, "dependencies of Aa are off, but it needs Dd, which is not in the base image"))

## Suggests on: suggested packages with their strong closure, not their Suggests.
r <- resolve(item("a", list("Aa", FALSE, TRUE)), installed = c(BASE, "Bb", "Cc", "Dd"))$a
stopifnot(identical(lock_names(r), c("Aa", "Ee", "Ff", "Gg")))
stopifnot(!"Hh" %in% lock_names(r))
stopifnot(identical(r$dropped, "Missing1"))

r <- resolve(item("a", list("Aa", TRUE, TRUE)))$a
stopifnot(identical(lock_names(r), c("Aa", "Bb", "Cc", "Dd", "Ee", "Ff", "Gg")))
stopifnot(identical(r$dropped, "Missing1"))

## Suggests off ignores suggested packages entirely.
r <- resolve(item("e", list("Ee", TRUE, FALSE)))$e
stopifnot(identical(lock_names(r), c("Ee", "Gg")), identical(r$dropped, character()))

## Several entries are merged and sorted in code-point order.
r <- resolve(item("m", list("zeta", FALSE, FALSE), list("Zeta.two", FALSE, FALSE),
                  list("Cc", TRUE, FALSE)))$m
stopifnot(identical(lock_names(r), c("Cc", "Zeta.two", "zeta")))

## Unknown packages and unresolvable strong dependencies are item errors.
r <- resolve(item("u", list("Nope", TRUE, FALSE)))$u
stopifnot(isFALSE(r$ok), identical(r$error, "unknown package Nope"), nrow(r$lock) == 0L)

r <- resolve(item("b", list("Broken", TRUE, FALSE)))$b
stopifnot(isFALSE(r$ok), identical(r$error, "unresolvable dependency Gone of Broken"))

r <- resolve(item("ub", list("UsesBroken", TRUE, FALSE)))$ub
stopifnot(identical(r$error, "unresolvable dependency Gone of Broken"))

r <- resolve(item("sb", list("SugBroken", FALSE, TRUE)))$sb
stopifnot(isFALSE(r$ok), identical(r$error, "unresolvable dependency Gone of Broken"))

r <- resolve(item("bd", list("Broken", FALSE, FALSE)))$bd
stopifnot(isFALSE(r$ok), identical(r$error, "dependencies of Broken are off, but it needs Gone, which is not in the base image"))

## Base packages never enter a lock.
r <- resolve(item("big", list("Big", TRUE, FALSE)))$big
stopifnot(!any(BASE %in% lock_names(r)))

## Install limit.
r <- resolve(item("big", list("Big", TRUE, FALSE)), max_install = 3L)$big
stopifnot(isFALSE(r$ok), grepl("more than the limit of 3", r$error, fixed = TRUE))
r <- resolve(item("big", list("Big", TRUE, FALSE)), max_install = 7L)$big
stopifnot(isTRUE(r$ok), nrow(r$lock) == 7L)

## Lock rows carry version, source repository and compilation flag.
r <- resolve(item("rows", list("Aa", TRUE, FALSE), list("Bin", TRUE, FALSE)))$rows
rows <- split(r$lock, r$lock$package)
stopifnot(identical(names(r$lock), c("package", "version", "repo", "needs_compilation")))
stopifnot(identical(unlist(rows$Aa), c(package = "Aa", version = "1.0", repo = "BioCsoft",
                                       needs_compilation = "TRUE")))
stopifnot(isTRUE(rows$Aa$needs_compilation))
stopifnot(identical(rows$Cc$repo, "CRAN"), identical(rows$Cc$version, "0.3-1"))
stopifnot(identical(rows$Bin$repo, "BioCcontainers"))
stopifnot(isFALSE(rows$Bb$needs_compilation), isFALSE(rows$Dd$needs_compilation))

## Repository attribution prefers the longest matching repository URL.
nested <- c(Outer = "https://h.example/a", Inner = "https://h.example/a/b")
ndb <- cbind(Package = c("p", "q"), Repository = c("https://h.example/a/src/contrib",
                                                   "https://h.example/a/b/src/contrib"))
stopifnot(identical(unname(rs$repo_names(ndb, nested)), c("Outer", "Inner")))

## Closures are memoised and shared between items without leaking between them.
cache <- rs$new_cache(DB)
first <- rs$strong_closures(c("Aa", "Ee"), DB, cache)
stopifnot(setequal(ls(cache$strong), c("Aa", "Ee")))
changed <- DB
changed["Aa", "Imports"] <- "Cc, Hh"
stopifnot(identical(rs$strong_closures("Aa", changed, cache)$Aa, first$Aa))

cache <- rs$new_cache(DB)
rs$prefetch(list(item("x", list("Aa", TRUE, TRUE)), item("y", list("Nope", TRUE, TRUE)),
                 item("z", list("Hh", FALSE, FALSE)), item("w", list("Ee", FALSE, TRUE))),
            DB, BASE, cache)
stopifnot(setequal(ls(cache$strong), c("Aa", "Ee", "Ff", "Hh")))
stopifnot(setequal(ls(cache$suggests), c("Aa", "Ee")))
stopifnot(setequal(ls(cache$direct), c("Ee", "Hh")))

items <- list(item("one", list("Aa", TRUE, FALSE)), item("two", list("Big", TRUE, TRUE)),
              item("three", list("Aa", FALSE, TRUE)), item("four", list("Nope", TRUE, TRUE)),
              item("five", list("Ee", TRUE, FALSE)))
together <- rs$resolve_items(items, DB, BASE, REPO_OF, 2500L)
stopifnot(identical(names(together), c("one", "two", "three", "four", "five")))
for (it in items) {
    alone <- rs$resolve_items(list(it), DB, BASE, REPO_OF, 2500L)[[it$key]]
    stopifnot(identical(together[[it$key]], alone))
}

## Invalid specs are item errors; duplicate keys are fatal.
bad <- list(key = "bad", spec = list(schema = 1L, packages = list(list(name = "Aa", deps = "yes",
                                                                      suggests = FALSE))))
r <- rs$resolve_items(list(bad), DB, BASE, REPO_OF, 2500L)$bad
stopifnot(isFALSE(r$ok), grepl("true or false", r$error))
r <- rs$resolve_items(list(list(key = "e", spec = list(schema = 1L, packages = list()))),
                      DB, BASE, REPO_OF, 2500L)$e
stopifnot(isFALSE(r$ok))
r <- rs$resolve_items(list(item("n", list("bad name", TRUE, FALSE))), DB, BASE, REPO_OF, 2500L)$n
stopifnot(isFALSE(r$ok))
stopifnot(inherits(try(rs$resolve_items(list(item("x", list("Aa", TRUE, FALSE)),
                                             item("x", list("Bb", TRUE, FALSE))),
                                        DB, BASE, REPO_OF, 2500L), silent = TRUE), "try-error"))

## JSON output keeps arrays as arrays and an empty item map as an object.
out <- tempfile(fileext = ".json")
results <- resolve(item("a", list("Aa", TRUE, TRUE)), item("u", list("Nope", TRUE, FALSE)))
rs$write_json(list(items = rs$as_json_items(results)), out)
parsed <- jsonlite::fromJSON(out, simplifyVector = FALSE)
stopifnot(identical(parsed$items$a$dropped, list("Missing1")))
stopifnot(is.null(parsed$items$a$error), identical(parsed$items$u$lock, list()))
stopifnot(identical(parsed$items$u$dropped, list()), isFALSE(parsed$items$u$ok))
stopifnot(identical(parsed$items$a$lock[[1L]],
                    list(package = "Aa", version = "1.0", repo = "BioCsoft", needs_compilation = TRUE)))
rs$write_json(list(items = rs$as_json_items(list())), out)
stopifnot(identical(readLines(out), "{\"items\":{}}"))

## Items file parsing.
writeLines('{"items":[{"key":"k","spec":{"schema":1,"packages":[{"name":"Aa","deps":true,"suggests":false}]}}]}', out)
parsed_items <- rs$read_items(out)
stopifnot(identical(lock_names(rs$resolve_items(parsed_items, DB, BASE, REPO_OF)$k), c("Aa", "Bb", "Cc", "Dd")))
writeLines('{"items":[{"spec":{}}]}', out)
stopifnot(inherits(try(rs$read_items(out), silent = TRUE), "try-error"))
unlink(out)

## Command line options.
opts <- rs$parse_args(c("--in=/work/items.json", "--out=/work/locks.json", "--max-install=10"))
stopifnot(identical(opts[["in"]], "/work/items.json"), identical(opts[["max-install"]], "10"))
stopifnot(identical(rs$max_install_option(NULL), 2500L), identical(rs$max_install_option("10"), 10L))
for (value in c("0", "-1", "1e3", "abc"))
    stopifnot(inherits(try(rs$max_install_option(value), silent = TRUE), "try-error"))
stopifnot(inherits(try(rs$parse_args("--bogus=1"), silent = TRUE), "try-error"))
stopifnot(inherits(try(rs$parse_args("items.json"), silent = TRUE), "try-error"))

## apt candidates.
policy <- c(
    "r-bioc-aa:",
    "  Installed: (none)",
    "  Candidate: 1.0-1.ca2404.1",
    "  Version table:",
    "     1.0-1.ca2404.1 500",
    "r-cran-cc:",
    "  Installed: (none)",
    "  Candidate: (none)",
    "r-bioc-cc:",
    "  Installed: (none)",
    "  Candidate: 0.3.1-1"
)
stopifnot(identical(rs$parse_apt_policy(policy),
                    c(`r-bioc-aa` = "1.0-1.ca2404.1", `r-cran-cc` = "", `r-bioc-cc` = "0.3.1-1")))
stopifnot(identical(rs$apt_names(c("Data.Table", "DESeq2"), c("CRAN", "BioCsoft")),
                    cbind(c("r-cran-data.table", "r-bioc-deseq2"), c("r-bioc-data.table", "r-cran-deseq2"))))

queried <- NULL
with_apt <- rs$add_apt_versions(resolve(item("a", list("Aa", TRUE, FALSE)), item("u", list("Nope", TRUE, FALSE))),
                                candidates_of = function(debs) {
                                    queried <<- debs
                                    c(`r-bioc-aa` = "1.0-1", `r-cran-cc` = "", `r-bioc-cc` = "0.3.1-1",
                                      `r-cran-dd` = "1.2-1", `r-bioc-dd` = "9.9-1")
                                })
stopifnot(identical(with_apt$a$lock$apt, c("1.0-1", "", "0.3.1-1", "1.2-1")))
stopifnot(identical(queried, sort(c("r-bioc-aa", "r-cran-aa", "r-bioc-bb", "r-cran-bb", "r-bioc-cc", "r-cran-cc",
                                    "r-bioc-dd", "r-cran-dd"), method = "radix")))
stopifnot(nrow(with_apt$u$lock) == 0L, is.character(with_apt$u$lock$apt))
rs$write_json(list(items = rs$as_json_items(with_apt)), out)
parsed <- jsonlite::fromJSON(out, simplifyVector = FALSE)
stopifnot(identical(parsed$items$a$lock[[2L]]$apt, ""), identical(parsed$items$u$lock, list()))
unlink(out)

## Holds: an older version while the package that needs it has the named version.
hold <- function(package, version, used_by, used_by_version, requires = "")
    data.frame(package = package, version = version, sha256 = "", used_by = used_by,
               used_by_version = used_by_version, requires = requires)
held_lock <- function(holds, ..., db = DB)
    rs$resolve_items(list(item("h", ...)), db, BASE, REPO_OF, installed = BASE, holds = holds)$h$lock
version_of <- function(lock, package) lock$version[match(package, lock$package)]

aa <- list("Aa", TRUE, FALSE)
lock <- held_lock(hold("Cc", "0.2", "Aa", "1.0"), aa)
stopifnot(identical(lock$package, c("Aa", "Bb", "Cc", "Dd")), identical(version_of(lock, "Cc"), "0.2"))
stopifnot(identical(version_of(lock, "Dd"), "1.2"))
## Another version of that package, or a lock without it, ends the hold.
stopifnot(identical(version_of(held_lock(hold("Cc", "0.2", "Aa", "1.1"), aa), "Cc"), "0.3-1"))
stopifnot(identical(version_of(held_lock(hold("Cc", "0.2", "Aa", "1.0"), list("Bb", TRUE, FALSE)), "Cc"), "0.3-1"))
stopifnot(identical(version_of(held_lock(hold("Cc", "0.2", "NotInDb", "1.0"), aa), "Cc"), "0.3-1"))
## A hold never raises a version.
stopifnot(identical(version_of(held_lock(hold("Cc", "0.4", "Aa", "1.0"), aa), "Cc"), "0.3-1"))
## Only the first of several holds of a package applies.
stopifnot(identical(version_of(held_lock(rbind(hold("Cc", "0.2", "Aa", "1.0"), hold("Cc", "0.2", "Bb", "2.1")), aa),
                               "Cc"), "0.2"))
## A package that asks for a later version wins; one that the held version satisfies does not.
newer <- DB
newer["Bb", "Imports"] <- "stats,\nCc (>= 0.3)"
stopifnot(identical(version_of(held_lock(hold("Cc", "0.2", "Aa", "1.0"), aa, db = newer), "Cc"), "0.3-1"))
newer["Bb", "Imports"] <- "stats, Cc (>= 0.2)"
stopifnot(identical(version_of(held_lock(hold("Cc", "0.2", "Aa", "1.0"), aa, db = newer), "Cc"), "0.2"))
## The current version of a package that is held too does not count, unless its own hold ends.
newer["Bb", "Imports"] <- "stats, Cc (>= 0.3)"
both <- rbind(hold("Cc", "0.2", "Aa", "1.0"), hold("Bb", "1.9", "Aa", "1.0"))
lock <- held_lock(both, aa, db = newer)
stopifnot(identical(version_of(lock, c("Bb", "Cc")), c("1.9", "0.2")))
newer["Dd", "Imports"] <- "Bb (>= 2.0)"
lock <- held_lock(both, aa, list("Dd", TRUE, FALSE), db = newer)
stopifnot(identical(version_of(lock, c("Bb", "Cc")), c(unname(DB["Bb", "Version"]), "0.3-1")))
## Packages that only the held version needs are added with their dependencies.
lock <- held_lock(hold("Cc", "0.2", "Aa", "1.0", "Ee stats"), aa)
stopifnot(identical(lock$package, c("Aa", "Bb", "Cc", "Dd", "Ee", "Gg")))
lock <- held_lock(hold("Cc", "0.2", "Aa", "1.0", "Gone"), aa)
stopifnot(identical(lock$package, c("Aa", "Bb", "Cc", "Dd")), identical(version_of(lock, "Cc"), "0.3-1"))
## The table in the repository is readable.
stopifnot(nrow(rs$read_holds(locate_builder_file("holds.tsv"))) > 0L)
