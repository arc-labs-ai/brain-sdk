/** Lifecycle discriminants shared by native and HTTP clients. */
export enum LifecycleStage {
  Extraction = 0,
  EntityResolution = 1,
  StatementIndexing = 2,
  LexicalPublication = 3,
  StatementVectors = 4,
  AutoEdges = 5,
  TemporalEdges = 6,
  /** The memory's embedding, written after the acknowledgement. */
  Embedding = 7,
}

export enum LifecycleFailureCause {
  PermanentProviderFailure = 0,
  RetryExhausted = 1,
  PublicationFailed = 2,
  InvalidData = 3,
}
