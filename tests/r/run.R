#!/usr/bin/env Rscript

## Runs every test-*.R file in this directory; stops at the first failure.

here <- local({
    file_arg <- sub("^--file=", "", grep("^--file=", commandArgs(FALSE), value = TRUE))
    if (length(file_arg)) dirname(normalizePath(file_arg[1L])) else file.path("tests", "r")
})

files <- sort(list.files(here, pattern = "^test-.*[.]R$", full.names = TRUE))
if (!length(files))
    stop("no test files in ", here)
for (file in files) {
    message("== ", basename(file))
    sys.source(file, envir = new.env(parent = globalenv()))
}
message(length(files), " test file(s) passed")
