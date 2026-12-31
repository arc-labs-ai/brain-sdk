# Disk IVF RECALL trace fixture

`resp_recall_trace_ivf` holds a RECALL response envelope and body plus their
JSON mirror. It records an executed disk IVF probe (strategy 5) and its
planned IVF path (path 3, null probe beam). The synthetic probe shows a
mixed cache, an erased chunk, and incomplete work. It also exercises zero,
2^53 + 1 and the maximum u64 as native integer counters.

Brain DB's corpus writer generated this supplemental fixture from engine
commit `7e6e80f738921edfd59c94cb567b967a46565350` with a scratch-only case.
In `crates/brain-protocol/tests/conformance.rs`, clone
`recall_trace_space_reads` after its case is registered, retain the first
space read, and use the response and read values from the JSON mirror.
Register the resulting frame with `resp_case("resp_recall_trace_ivf",
ResponseBody::Recall(frame.clone()), &frame)`.

In a scratch clone under the work tree, apply that case and generate with
the Linux Cargo runner. Set the example's scratch output root to the
runner's writable `/out` mount.

```sh
SRC="$scratch/brain-db" BRAIN_CARGO_OUT="$scratch/engine-corpus" \
  .work/bin/brain-db-cargo.sh run --locked -p brain-protocol \
  --example write_conformance_corpus -- /out/ivf
```

Copy the resulting `resp_recall_trace_ivf.bin` and JSON mirror into this
directory. The upstream corpus and its provenance are in [../corpus](../corpus/).
