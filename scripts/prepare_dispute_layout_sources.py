"""Append exact Poppler layout excerpts to a frozen dispute input snapshot."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import uuid
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

try:
    from . import dispute_experiment as exp
except ImportError:  # Direct CLI invocation.
    import dispute_experiment as exp


def prepare(inputs, corpus, reference, pdf_root, excerpts):
    augmented = deepcopy(inputs)
    provenance = {}
    pages = {}
    pdf_root = pdf_root.resolve()
    extractor = shutil.which("pdftotext")
    if not extractor:
        raise FileNotFoundError("pdftotext is required for PDF layout extraction")
    executable = str(Path(extractor).resolve())
    for excerpt in excerpts:
        code, page, first, last, kind = (
            excerpt[key] for key in ("paper", "page", "first_line", "last_line", "kind")
        )
        paper = corpus["papers"][code]
        pdf = (pdf_root / paper["path"]).resolve()
        expected = paper["sha256"]
        if not pdf.is_relative_to(pdf_root) or augmented["papers"][code]["file_sha256"] != expected:
            raise ValueError(f"{code}: PDF does not belong to the frozen snapshot")
        if not 0 < page <= paper["pages"] or not 0 < first <= last or kind not in ("table", "prose"):
            raise ValueError(f"{code}: invalid layout excerpt bounds")
        if (code, page) not in pages:
            if sha256(pdf.read_bytes()).hexdigest() != expected:
                raise ValueError(f"{code}: PDF fingerprint differs")
            output = subprocess.run(  # noqa: S603 - fixed flags and a checked local PDF path
                [executable, "-layout", "-enc", "UTF-8", "-f", str(page), "-l", str(page), str(pdf), "-"],
                capture_output=True,
                check=True,
                timeout=30,
            ).stdout.decode("utf-8")
            pages[code, page] = output.splitlines()
        lines = pages[code, page]
        if last > len(lines):
            raise ValueError(f"{code}: layout excerpt exceeds page")
        text = "\n".join(lines[first - 1 : last])
        if not text.strip() or (kind == "table" and len(re.findall(r"(?mi)^\s*Table \d+\s*[:|]", text)) != 1):
            raise ValueError(f"{code}: table excerpt must contain exactly one caption")
        eid = f"layout-{kind}-" + str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"{expected}/{page}/{first}/{last}/{kind}")
        )
        if eid in provenance:
            raise ValueError(f"{code}: duplicate layout excerpt")
        augmented["papers"][code]["sources"][eid] = {"page": page, "text": text}
        provenance[eid] = {
            **excerpt,
            "relative_pdf": paper["path"],
            "file_sha256": expected,
            "text_sha256": sha256(text.encode()).hexdigest(),
        }
    return augmented, exp.bind_reference(corpus, augmented, reference), provenance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inputs", "corpus", "reference", "pdf_root", "excerpts", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    inputs, corpus, reference, excerpts = map(
        exp.read_json, (args.inputs, args.corpus, args.reference, args.excerpts)
    )
    augmented, labels, provenance = prepare(inputs, corpus, reference, args.pdf_root, excerpts)
    args.output.mkdir(parents=True, exist_ok=False)
    exp.write_new(args.output / "inputs.json", augmented)
    exp.write_new(args.output / "labels.json", labels)
    exp.write_new(args.output / "layout_sources.json", provenance)


if __name__ == "__main__":
    main()
