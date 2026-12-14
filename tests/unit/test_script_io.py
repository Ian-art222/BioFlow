import pytest

from bioflow.core.script_io import infer_io


@pytest.mark.parametrize(
    ("suffix", "source", "expected"),
    [
        (
            ".py",
            """from pathlib import Path
base = Path("A") / "data"
df = pd.read_csv(base / "in.csv")
df.to_csv(path_or_buf=os.path.join("A", "out.csv"))
Path(f"{base}/note.txt").write_text("content")
with open(file=filename, mode="rb") as handle: pass
open("again.csv", "a+")
# open("comment")
""",
            [
                (3, "input", "A/data/in.csv"),
                (4, "output", "A/out.csv"),
                (5, "output", "A/data/note.txt"),
                (6, "input", None),
                (7, "input", "again.csv"),
                (7, "output", "again.csv"),
            ],
        ),
        (
            ".R",
            """base <- "A"
x <- readRDS(file.path(base, "in.rds")) # read.csv("skip.csv")
utils::write.csv(
    transform(x, n=1), file = paste0(base, "/out.csv"))
ggsave(filename="plot#1.pdf", plot=p)
print('readLines("fake")')
y = read.table(getfile())
""",
            [
                (2, "input", "A/in.rds"),
                (3, "output", "A/out.csv"),
                (5, "output", "plot#1.pdf"),
                (7, "input", None),
            ],
        ),
        (
            ".sh",
            """base="A"
cat "$base/in file" > "A/out.txt" # > ignore
sort < "$MISSING" >> A/result
echo 'x > y'
""",
            [
                (2, "input", "A/in file"),
                (2, "output", "A/out.txt"),
                (3, "input", None),
                (3, "output", "A/result"),
            ],
        ),
    ],
)
def test_infer(suffix, source, expected):
    assert [(i.line, i.role, i.path) for i in infer_io(suffix, source)] == expected


def test_dynamic_reassignment_and_functions():
    code = 'p = "first"\np = choose()\nopen(p)\ndef f(p):\n    open(p)\n'
    assert [i.path for i in infer_io(".py", code)] == [None, None]
    assert infer_io(".R", 'p <- "x"\np <- unknown()\nread.csv(p)')[0].path is None
    assert infer_io(".sh", "cat $(choose) > dest")[0].path is None


def test_generic_shell_file_flags_and_descriptor():
    hints = infer_io(".bash", "tool --input in.tsv --output=out.tsv 2>&1\ncat values 2> log")
    assert [(h.role, h.path) for h in hints] == [
        ("input", "in.tsv"),
        ("output", "out.tsv"),
        ("input", "values"),
        ("output", "log"),
    ]


def test_no_stale_bindings():
    assert infer_io(".py", 'p="old"\np,q=get()\nopen(p)')[0].path is None
    assert infer_io(".py", 'p="old"\nfor p in names:\n    open(p)')[0].path is None
    assert infer_io(".R", 'p <- "old"\np <-\n  choose()\nreadRDS(p)')[0].path is None
