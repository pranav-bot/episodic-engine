# Human usefulness benchmark fixture sources

This fixture holds tiny, real slices of three public legal/enterprise retrieval
benchmarks (four dataset slugs). It exists so the fixed-task human usefulness
benchmark runs offline with zero model calls and zero downloads. Full datasets
stay out of the repository; the revisions below pin exactly which dataset snapshot
the excerpts came from so a later run can be compared.

All Markdown files under `corpus/` are excerpts reformatted as Markdown
(headings, sections) from the original records; no text was synthesized.

| Dataset | Corpus slug | URL | Revision | License | Documents taken | Tasks |
|---|---|---|---|---|---|---|
| Legal RAG Bench (Isaacus) | `corpus/isaacus` | https://huggingface.co/datasets/isaacus/legal-rag-bench | `ed079010242cc3e3279c291bde98e622da5deb2c` | CC BY-NC-SA 4.0 | 10 | 3 |
| HousingQA (RegLab) | `corpus/housing_qa` | https://huggingface.co/datasets/reglab/housing_qa | `761550cc974fa1d9141ffd39014db89efa2a7230` | CC BY-SA 4.0 | 12 | 1 |
| Bar Exam QA (RegLab) | `corpus/barexam_qa` | https://huggingface.co/datasets/reglab/barexam_qa | `b7c245a7e4739f6c785faa2489e283c8daa449d1` | CC BY-SA 4.0 | 16 | 2 |
| EnterpriseRAG-Bench (Onyx) | `corpus/enterprise_rag` | https://github.com/onyx-dot-app/EnterpriseRAG-Bench | `d36685e273713975ee20299bbf1ab64165575b3c` | MIT | 16 | 5 |

Total: 54 Markdown documents, 11 fixed tasks. RegLab's two datasets are part of
the RegLab legal retrieval collection:
https://huggingface.co/collections/reglab/a-reasoning-focused-legal-retrieval-benchmark

## What was taken

- **isaacus/legal-rag-bench**: 10 documents, one per Criminal Charge Book section title
  (the Judicial College of Victoria Criminal Charge Book is the source text). Three
  tasks come from the dataset's question/passage pairs; the other seven documents are
  non-relevant sections kept as distractors.
- **reglab/housing_qa**: 12 Wyoming statute sections (one gold statute for one question,
  plus 11 related/other Wyoming statutes as distractors).
- **reglab/barexam_qa**: 16 bar-exam passages (two gold passages for two questions, plus
  14 other passages as distractors).
- **onyx-dot-app/EnterpriseRAG-Bench**: 16 documents from the synthetic company
  "Redwood Inference" (the expected documents for five questions, plus eight other
  documents as distractors). Images in the original JSON are never decoded.

## Attribution and license notice

- Legal RAG Bench © Isaacus, released under CC BY-NC-SA 4.0 (Attribution-NonCommercial-ShareAlike
  4.0 International). The excerpted text derives from the Judicial College of Victoria
  Criminal Charge Book.
- HousingQA and Bar Exam QA © Stanford RegLab, released under CC BY-SA 4.0
  (Attribution-ShareAlike 4.0 International).
- EnterpriseRAG-Bench © Onyx (onyx-dot-app), released under the MIT License.

The excerpts are reproduced only for local benchmark and test purposes, with
attribution, and remain under their original licenses. The dataset authors do not
endorse this project or its results.
