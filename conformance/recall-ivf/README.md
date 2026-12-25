# Disk IVF RECALL trace fixture

`resp_recall_trace_ivf` holds a RECALL response envelope and body plus their
JSON mirror. The plan encodes path 3 and a null probe beam, as introduced in
Brain DB `f65866b4`.

Brain DB's `write_conformance_corpus` example generated this supplemental SDK
fixture at engine revision `d588a71f52c072c7af1fc8f58f691ec54e3c066e` with a scratch-only case.
Start with `resp_recall_trace_space_reads`, retain the first space read, and
set the frame degradation to `SemanticApproximate`. Set the read strategy to
`CodesThenRescore` and `frames_opened` to 1. Set the plan to `Ivf`,
`Unfiltered` and `ef: None`. Encode it with the existing `resp_case` writer.
The vendored upstream byte corpus and its own source pin are in
[`../corpus/`](../corpus/).
