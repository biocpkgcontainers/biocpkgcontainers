## Offline tests for builder/install.R; nothing is installed.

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

ins <- new.env()
source(locate_builder_file("install.R"), local = ins)

HOLDS <- c("package\tversion\tsha256\tused_by\tused_by_version\trequires",
           "b\t2.0\tb0\tuser1\t1.0\t", "b\t2.0\tb0\tuser2\t1.0\t", "c\t1.4\tc0\tuser1\t1.0\tx y")

write_context <- function(lock_lines, spec_json) {
    dir <- tempfile("context")
    dir.create(dir)
    writeLines(lock_lines, file.path(dir, "lock.tsv"))
    writeLines(spec_json, file.path(dir, "spec.json"))
    writeLines(HOLDS, file.path(dir, "holds.tsv"))
    dir
}

## Lock files.
context <- write_context(c("package\tversion", "a\t1.0", "b\t2.0", "c\t1.5", "d\t1.0-3", "e\t0.1"),
                         '{"packages":[{"deps":true,"name":"a","suggests":false}],"schema":1}')
lock <- ins$read_lock(file.path(context, "lock.tsv"))
stopifnot(identical(lock$package, c("a", "b", "c", "d", "e")))
stopifnot(identical(lock$version, c("1.0", "2.0", "1.5", "1.0-3", "0.1")))
bad <- tempfile()
writeLines(c("name\tversion", "a\t1"), bad)
stopifnot(inherits(try(ins$read_lock(bad), silent = TRUE), "try-error"))

## Packages to install: missing ones and those installed at a lower version.
installed <- c(a = "1.0", b = "1.9", c = "1.6", d = "1.0-2")
stopifnot(identical(ins$todo_packages(lock, installed), c("b", "d", "e")))
stopifnot(identical(ins$missing_packages(lock, installed), "e"))
stopifnot(identical(ins$todo_packages(lock[0, ], installed), character()))
stopifnot(identical(ins$todo_packages(lock, character()), lock$package))
## A held package is also replaced when a higher version is installed.
stopifnot(identical(ins$todo_packages(lock, installed, "c"), c("b", "c", "d", "e")))
stopifnot(identical(ins$todo_packages(lock, installed, "a"), c("b", "d", "e")))

## Held packages: those locked at the version of a hold, once each.
held <- ins$held_packages(lock, file.path(context, "holds.tsv"))
stopifnot(identical(names(held), c("package", "version", "sha256")))
stopifnot(identical(held$package, "b"), identical(held$version, "2.0"), identical(held$sha256, "b0"))

## The held version is the only one that available.packages() returns.
make_source <- function(name, version, contrib) {
    src <- file.path(tempfile("src"), name)
    dir.create(src, recursive = TRUE)
    dir.create(contrib, recursive = TRUE, showWarnings = FALSE)
    writeLines(c(paste("Package:", name), paste("Version:", version)), file.path(src, "DESCRIPTION"))
    path <- file.path(contrib, sprintf("%s_%s.tar.gz", name, version))
    owd <- setwd(dirname(src))
    on.exit(setwd(owd))
    utils::tar(path, name, compression = "gzip", tar = "internal")
    path
}
upstream <- tempfile("upstream")
for (p in list(c("heldpkg", "2.0"), c("otherpkg", "3.0")))
    make_source(p[[1L]], p[[2L]], utils::contrib.url(upstream, "source"))
tools::write_PACKAGES(utils::contrib.url(upstream, "source"), type = "source")
archived <- make_source("heldpkg", "1.5", tempfile("archive"))
fetch <- function(package, version, dir) {
    stopifnot(identical(c(package, version), c("heldpkg", "1.5")))
    dest <- file.path(dir, basename(archived))
    file.copy(archived, dest)
    dest
}
one <- data.frame(package = "heldpkg", version = "1.5", sha256 = unname(tools::sha256sum(archived)))
filters <- getOption("available_packages_filters")
repository <- ins$use_held(one, fetch)
db <- utils::available.packages(repos = c(repository, paste0("file://", normalizePath(upstream))), type = "source")
options(available_packages_filters = filters)
stopifnot(identical(unname(db[c("heldpkg", "otherpkg"), "Version"]), c("1.5", "3.0")), nrow(db) == 2L)
one$sha256 <- strrep("0", 64L)
stopifnot(inherits(try(ins$use_held(one, fetch), silent = TRUE), "try-error"))
stopifnot(identical(ins$use_held(one[0L, ]), character()))

## The compiler flag applies only to locks with a package that needs it.
makevars <- Sys.getenv("R_MAKEVARS_USER", NA)
Sys.unsetenv("R_MAKEVARS_USER")
stopifnot(!ins$allow_int_conversion(lock), identical(Sys.getenv("R_MAKEVARS_USER"), ""))
stopifnot(ins$allow_int_conversion(data.frame(package = c("a", "metahdep"), version = "1.0")))
stopifnot(identical(readLines(Sys.getenv("R_MAKEVARS_USER")), "CFLAGS += -Wno-error=int-conversion"))
if (is.na(makevars)) Sys.unsetenv("R_MAKEVARS_USER") else Sys.setenv(R_MAKEVARS_USER = makevars)

## Installed versions come from the first library that has a package.
versions <- ins$installed_versions()
stopifnot(!anyDuplicated(names(versions)), "jsonlite" %in% names(versions))

## Load check of deps = true entries in a fresh R session.
entries <- list(list(name = "stats", deps = TRUE, suggests = FALSE),
                list(name = "notAnInstalledPkg", deps = TRUE, suggests = FALSE),
                list(name = "alsoNotInstalled", deps = FALSE, suggests = TRUE))
stopifnot(identical(unname(ins$load_failures(entries)), "notAnInstalledPkg"))
stopifnot(identical(unname(ins$load_failures(list())), character()))

## Reports.
report_dir <- tempfile("report")
ins$write_reports(report_dir, context, lock, installed, "e", "x")
stopifnot(setequal(list.files(report_dir), c("spec.json", "lock.tsv", "installed.tsv",
                                             "missing.txt", "load-failures.txt")))
stopifnot(identical(readLines(file.path(report_dir, "installed.tsv")),
                    c("package\tversion", "a\t1.0", "b\t1.9", "c\t1.6", "d\t1.0-2")))
stopifnot(identical(readLines(file.path(report_dir, "missing.txt")), "e"))
stopifnot(identical(readLines(file.path(report_dir, "load-failures.txt")), "x"))
stopifnot(identical(readLines(file.path(report_dir, "lock.tsv")), readLines(file.path(context, "lock.tsv"))))

## Packages still missing after the first call are retried together, so that
## install.packages() orders them by dependency.
calls <- list()
real_installed_versions <- ins$installed_versions
ins$installed_versions <- function() c(zz = "1.0")
ins$install <- function(packages, ...) calls[[length(calls) + 1L]] <<- packages
ins$install_lock(data.frame(package = c("IRanges", "S4Vectors", "zz"), version = "1.0"), held[0L, ])
stopifnot(identical(calls, list(c("IRanges", "S4Vectors"), c("IRanges", "S4Vectors"))))
ins$installed_versions <- real_installed_versions

## main(): strict mode decides the exit status; installs are stubbed.
ins$configure <- function() invisible()
installs <- list()
ins$install <- function(packages, ...) installs[[length(installs) + 1L]] <<- packages

have <- ins$installed_versions()[["jsonlite"]]
ok_context <- write_context(c("package\tversion", paste0("jsonlite\t", have)),
                            '{"packages":[{"deps":true,"name":"jsonlite","suggests":false}],"schema":1}')
run_main <- function(context, strict) {
    report <- tempfile("report")
    Sys.setenv(STRICT = strict, REPORT_DIR = report)
    on.exit(Sys.unsetenv(c("STRICT", "REPORT_DIR")))
    list(status = ins$main(context), report = report)
}
res <- run_main(ok_context, "1")
stopifnot(identical(res$status, 0L), !length(installs))
stopifnot(identical(readLines(file.path(res$report, "missing.txt")), character()))

missing_context <- write_context(c("package\tversion", "notAnInstalledPkg\t1.0"),
                                 '{"packages":[{"deps":true,"name":"notAnInstalledPkg","suggests":false}],"schema":1}')
res <- run_main(missing_context, "1")
stopifnot(identical(res$status, 1L))
stopifnot(identical(installs, list("notAnInstalledPkg", "notAnInstalledPkg")))
stopifnot(identical(readLines(file.path(res$report, "missing.txt")), "notAnInstalledPkg"))
stopifnot(identical(readLines(file.path(res$report, "load-failures.txt")), "notAnInstalledPkg"))
stopifnot(identical(run_main(missing_context, "0")$status, 0L))
stopifnot(inherits(try(ins$main(character()), silent = TRUE), "try-error"))

## jsonlite is already available here, so nothing is installed.
stopifnot(is.null(ins$ensure_jsonlite(character())), "jsonlite" %in% loadedNamespaces())
