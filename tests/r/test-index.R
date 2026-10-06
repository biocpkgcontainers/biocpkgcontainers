## Offline tests for scripts/index.R.

locate_index_script <- function() {
    file_arg <- sub("^--file=", "", grep("^--file=", commandArgs(FALSE), value = TRUE))
    candidates <- c(
        if (length(file_arg)) file.path(dirname(file_arg[1L]), "..", "..", "scripts", "index.R"),
        file.path(getwd(), "scripts", "index.R")
    )
    found <- candidates[file.exists(candidates)]
    if (!length(found))
        stop("cannot find scripts/index.R")
    normalizePath(found[1L])
}

ix <- new.env()
sys.source(locate_index_script(), envir = ix)

expect_error <- function(expr, pattern) {
    message <- tryCatch({ expr; NULL }, error = conditionMessage)
    if (is.null(message))
        stop("expected an error matching ", pattern)
    if (!grepl(pattern, message))
        stop("error '", message, "' does not match ", pattern)
}

## ------------------------------------------------------------------ fixture

repos <- c(
    BioCcontainers = "https://example.org/containers",
    BioCsoft = "https://example.org/bioc",
    BioCann = "https://example.org/annotation",
    CRAN = "https://example.org/cran"
)
contrib <- function(repo) paste0(repos[[repo]], "/src/contrib")

db_rows <- function(rows) {
    columns <- c("Package", "Version", "Depends", "Imports", "LinkingTo",
                 "Suggests", "Repository")
    m <- do.call(rbind, lapply(rows, function(r) {
        r <- utils::modifyList(list(Depends = NA, Imports = NA, LinkingTo = NA,
                                    Suggests = NA), r)
        r$Repository <- contrib(r$repo)
        vapply(columns, function(col) as.character(r[[col]]), character(1L))
    }))
    rownames(m) <- m[, "Package"]
    m
}

deseq2 <- list(Package = "DESeq2", Version = "1.50.0",
               Depends = "R (>= 4.0.0), S4Vectors (>= 0.40), methods",
               Imports = "ggplot2,\n    Rcpp (>= 1.0)", LinkingTo = "Rcpp",
               Suggests = "testthat, abc, notOnAnyRepo")
rcpp <- list(Package = "Rcpp", Version = "1.1.0", Imports = "methods, utils")
orphan <- list(Package = "orphan", Version = "0.1", repo = "BioCcontainers")

listing <- db_rows(list(
    c(deseq2, repo = "BioCcontainers"),
    c(deseq2, repo = "BioCsoft"),
    c(rcpp, repo = "BioCcontainers"),
    c(rcpp, repo = "CRAN"),
    orphan,
    list(Package = "S4Vectors", Version = "0.48.0", Depends = "methods, utils",
         repo = "BioCsoft"),
    list(Package = "org.Hs.eg.db", Version = "3.22.0",
         Depends = "R (>= 2.7.0), AnnotationDbi (>= 1.71)", repo = "BioCann"),
    list(Package = "zlibbioc", Version = "1.56.0", Imports = "gone",
         repo = "BioCsoft"),
    list(Package = "Zeta", Version = "1.0", repo = "BioCsoft"),
    list(Package = "abc", Version = "2.0", Imports = "Zeta", repo = "CRAN"),
    list(Package = "bioCRAN", Version = "0.3", Imports = "S4Vectors",
         repo = "CRAN"),
    list(Package = "ggplot2", Version = "4.0.0", Imports = "grid, stats",
         repo = "CRAN")
))
db <- listing[!duplicated(listing[, "Package"]), , drop = FALSE]

long_title <- paste(rep("word", 40), collapse = " ")
metadata <- list(
    BioCsoft = ix$metadata_frame(
        c("DESeq2", "S4Vectors", "zlibbioc", "Zeta", "NotInPackages"),
        c("Differential gene expression analysis\n    based on the negative binomial distribution",
          "Foundation of vector-like and list-like containers",
          "An R packaged zlib-1.2.5", long_title, "Listed only in VIEWS"),
        c(FALSE, FALSE, TRUE, FALSE, FALSE)),
    BioCbooks = ix$metadata_frame(),
    BioCann = ix$metadata_frame("org.Hs.eg.db", "Genome wide annotation for Human"),
    CRAN = ix$metadata_frame(
        c("Rcpp", "ggplot2", "bioCRAN", "abc", "DESeq2"),
        c("Seamless R and C++ Integration",
          "Create \"Elegant\" Data Visualisations\tUsing the Grammar of Graphics",
          "Café — analyses", "", "Wrong repository"))
)
base <- c("base", "methods", "utils", "stats", "grid", "tools")

labels <- ix$repo_labels(db, listing, repos)
index <- ix$build_index(db, labels, ix$source_repos(repos), metadata, base)
pkgs <- index$packages
row_of <- function(name) match(name, pkgs$name)
deps_of <- function(field, name) pkgs$name[index[[field]][[row_of(name)]] + 1L]

## -------------------------------------------------------------- arguments

opts <- ix$parse_args(c("--branch=release", "--out=/tmp/x"))
stopifnot(identical(opts$branch, "release"), identical(opts$out, "/tmp/x"),
          identical(opts$bioc2u, FALSE), is.null(opts$bioc_version))
opts <- ix$parse_args(c("--branch=devel", "--out=d", "--bioc2u=true",
                        "--bioc-version=3.24"))
stopifnot(identical(opts$bioc2u, TRUE), identical(opts$bioc_version, "3.24"))
expect_error(ix$parse_args(c("--branch=main", "--out=d")), "invalid --branch")
expect_error(ix$parse_args("--branch=release"), "--out is required")
expect_error(ix$parse_args(c("--branch=release", "--out=d", "--bioc2u=yes")),
             "invalid --bioc2u")
expect_error(ix$parse_args(c("--branch=release", "--out=d", "--bioc-version=3.x")),
             "invalid --bioc-version")
expect_error(ix$parse_args(c("--branch=release", "--out=d", "--force=1")),
             "unknown option")
expect_error(ix$parse_args(c("--branch=release", "--out=d", "stray")),
             "unrecognised")
expect_error(ix$parse_args(c("--branch=release", "--branch=devel", "--out=d")),
             "more than once")

## ------------------------------------------------------------ repo labels

stopifnot(
    identical(ix$source_repos(repos), c("BioCsoft", "BioCann", "CRAN")),
    identical(unname(labels[c("DESeq2", "Rcpp", "S4Vectors", "org.Hs.eg.db", "abc")]),
              c("BioCsoft", "CRAN", "BioCsoft", "BioCann", "CRAN")),
    is.na(labels[["orphan"]])
)
stopifnot(isTRUE(ix$check_listing(listing, repos)))
expect_error(ix$check_listing(listing[listing[, "Repository"] != contrib("BioCann"), ],
                              repos), "BioCann")

## --------------------------------------------------------------- rows

stopifnot(
    identical(index$repos, c("BioCsoft", "BioCann", "CRAN")),
    identical(pkgs$name, c("DESeq2", "Rcpp", "S4Vectors", "Zeta", "abc",
                           "bioCRAN", "ggplot2", "org.Hs.eg.db", "zlibbioc")),
    identical(index$dropped, "orphan"),
    identical(pkgs$version[row_of("DESeq2")], "1.50.0"),
    identical(pkgs$repo[row_of(c("DESeq2", "org.Hs.eg.db", "Rcpp"))], c(0L, 1L, 2L)),
    is.integer(pkgs$repo), is.integer(pkgs$flags)
)

stopifnot(
    identical(pkgs$title[row_of("DESeq2")],
              "Differential gene expression analysis based on the negative binomial distribution"),
    identical(pkgs$title[row_of("ggplot2")],
              "Create \"Elegant\" Data Visualisations Using the Grammar of Graphics"),
    identical(pkgs$title[row_of("bioCRAN")], "Café — analyses"),
    identical(pkgs$title[row_of("abc")], ""),
    identical(pkgs$title[row_of("org.Hs.eg.db")], "Genome wide annotation for Human"),
    identical(pkgs$title[row_of("Rcpp")], "Seamless R and C++ Integration"),
    nchar(pkgs$title[row_of("Zeta")]) <= 120L,
    startsWith(long_title, pkgs$title[row_of("Zeta")]),
    !grepl(" $", pkgs$title[row_of("Zeta")])
)

## ------------------------------------------------------------- dependencies

stopifnot(
    identical(deps_of("strong", "DESeq2"), c("Rcpp", "S4Vectors", "ggplot2")),
    identical(deps_of("suggests", "DESeq2"), "abc"),
    identical(deps_of("strong", "bioCRAN"), "S4Vectors"),
    identical(deps_of("strong", "abc"), "Zeta"),
    identical(deps_of("strong", "Rcpp"), character()),
    identical(deps_of("strong", "org.Hs.eg.db"), character()),
    all(vapply(index$strong, function(i) !is.unsorted(i, strictly = TRUE), logical(1L)))
)

## ------------------------------------------------------------------ flags

flags <- stats::setNames(pkgs$flags, pkgs$name)
stopifnot(
    flags[["org.Hs.eg.db"]] == ix$FLAG_UNRESOLVED,
    flags[["zlibbioc"]] == ix$FLAG_UNRESOLVED + ix$FLAG_DEPRECATED,
    sum(flags != 0L) == 2L
)

## ---------------------------------------------------------------- titles

stopifnot(
    identical(ix$clean_title(c("  a \n\t b  ", NA)), c("a b", "")),
    nchar(ix$clean_title(strrep("é", 130))) == 120L,
    identical(ix$as_utf8("caf\xe9"), "café"),
    identical(Encoding(ix$as_utf8("caf\xc3\xa9")), "UTF-8")
)

views_dir <- tempfile("views")
dir.create(views_dir)
writeLines(c("Package: A", "Title: First line", "  second line", "PackageStatus: Deprecated",
             "", "Package: B", "Title: Plain"), file.path(views_dir, "VIEWS"))
views <- ix$read_views(paste0("file://", views_dir, "/"), attempts = 1L)
stopifnot(identical(views$Package, c("A", "B")),
          identical(views$Deprecated, c(TRUE, FALSE)),
          identical(ix$clean_title(views$Title[1L]), "First line second line"))

cran_rds <- tempfile(fileext = ".rds")
saveRDS(cbind(Package = c("x1", "x2"), Title = c("One", "Two"), Version = "1"),
        cran_rds)
cran <- ix$read_cran_db(paste0("file://", cran_rds), attempts = 1L)
stopifnot(identical(cran$Title, c("One", "Two")), !any(cran$Deprecated))

## ------------------------------------------------------------- documents

generated <- "2026-10-06T00:00:00Z"
out <- tempfile("index")
dir.create(out)
ix$write_json(ix$index_document(index, "release", "3.23", generated),
              file.path(out, "index.json"))
ix$write_json(ix$deps_document(index), file.path(out, "deps.json"))
ix$write_json(ix$names_document(index, "3.23", TRUE), file.path(out, "names.json"))

raw_index <- readBin(file.path(out, "index.json"), "raw", 1e6)
text <- rawToChar(raw_index)
Encoding(text) <- "UTF-8"
stopifnot(
    validUTF8(text),
    startsWith(text, paste0('{"schema":1,"branch":"release","bioc_version":"3.23",',
                            '"generated":"', generated, '","repos":["BioCsoft","BioCann","CRAN"],',
                            '"packages":[["DESeq2","1.50.0",0,"Differential')),
    grepl('["bioCRAN","0.3",2,"Café — analyses",0]', text, fixed = TRUE),
    grepl('"Create \\"Elegant\\" Data', text, fixed = TRUE),
    grepl('["zlibbioc","1.56.0",0,"An R packaged zlib-1.2.5",3]', text, fixed = TRUE),
    !grepl("\n", substr(text, 1L, nchar(text) - 1L), fixed = TRUE),
    endsWith(text, "]]}\n"),
    !file.exists(file.path(out, "index.json.partial"))
)
parsed <- jsonlite::fromJSON(file.path(out, "index.json"), simplifyVector = FALSE)
stopifnot(length(parsed$packages) == nrow(pkgs),
          identical(parsed$packages[[row_of("bioCRAN")]][[4L]], "Café — analyses"))

deps_text <- readLines(file.path(out, "deps.json"), warn = FALSE)
deps <- jsonlite::fromJSON(file.path(out, "deps.json"), simplifyVector = FALSE)
stopifnot(
    grepl('"strong":[[1,2,6],[],[],[],[3],[2],[],[],[]]', deps_text, fixed = TRUE),
    grepl('"suggests":[[4],[],[],[],[],[],[],[],[]]', deps_text, fixed = TRUE),
    identical(deps$schema, 1L)
)

names_text <- readLines(file.path(out, "names.json"), warn = FALSE)
stopifnot(startsWith(names_text, '{"schema":1,"bioc_version":"3.23","bioc2u":true,"names":["DESeq2","Rcpp",'))
single <- list(packages = data.frame(name = "OnlyOne"))
stopifnot(identical(as.character(ix$to_json(ix$names_document(single, "3.24", FALSE))),
                    '{"schema":1,"bioc_version":"3.24","bioc2u":false,"names":["OnlyOne"]}'))

## ------------------------------------------------------------------ meta

meta_path <- file.path(out, "meta.json")
stopifnot(is.null(ix$read_meta(meta_path)))
ix$write_json(ix$meta_document(NULL, "release", "3.23", TRUE, generated), meta_path)
ix$write_json(ix$meta_document(ix$read_meta(meta_path), "devel", "3.24", FALSE,
                               "2026-10-06T01:00:00Z"), meta_path)
stopifnot(identical(
    readLines(meta_path, warn = FALSE),
    paste0('{"generated":"2026-10-06T01:00:00Z","branches":{',
           '"devel":{"bioc_version":"3.24","bioc2u":false},',
           '"release":{"bioc_version":"3.23","bioc2u":true}}}')
))

message("test-index.R: ok")
