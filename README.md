# PEEK: Protein Engineering Efficiency Kit

PEEK is a free web toolkit for molecular biology. Design primers, plan
mutations and explore your sequence.

**Use it online: [peekbiology.com](https://peekbiology.com)**

## Tools

- **Silent mutations**: introduce restriction sites through synonymous changes
  that preserve the protein sequence, then design site-directed mutagenesis
  (SDM) primers for the one you pick.
- **Enzyme insertion**: design primers that introduce a restriction enzyme
  recognition site at your chosen position.
- **Amino acid insertion**: insert a peptide, tag or DNA sequence with primers
  and homology arms.
- **Indels and amplification**: amplify a target region or design a deletion
  with adjustable primer placement.
- **Insertion verification**: design flanking primers to tell edited and
  unedited products apart on a gel.
- **Sequence visualizer**: map primers, inspect mutations and bring results
  from the other tools into one sequence view.

Results are calculated by fixed algorithms, not by AI predictions, so the same
input always gives the same output.

Every tool works without an account. An optional account adds a library of
saved results, run history, sharing with collaborators, and an inbox.

## What is in this repository

Each folder is one full version of PEEK, from `PEEK v1.04` to `PEEK v1.14`.
The newest is **`PEEK v1.14`**. Inside each folder, `README.txt` says what
changed in that version and `VALIDATION.txt` lists the checks that were run.

## Run it on your own computer

You need Python. In the `PEEK v1.14` folder:

```
pip install -r requirements.txt
python run_preview.py
```

Then open <http://localhost:5000> in your browser. More detail is in that folder's `README.txt`,
and `DEPLOY.md` covers hosting.

## Paper

PEEK preprint: <https://doi.org/10.64898/2026.10.29.762953>

## Authors and contact

Kevin Ghobadi and Nathan Kura. Questions and feedback:
[contact@peekbiology.com](mailto:contact@peekbiology.com)

## License

MIT. See [LICENSE](LICENSE).
