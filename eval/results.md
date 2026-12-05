### Retrieval (is the answer chunk in the top 4?)

| Retriever | Hit rate | MRR |
|---|---|---|
| dense | 18/24 (75%) | 0.53 |
| bm25 | 23/24 (96%) | 0.82 |
| hybrid | 23/24 (96%) | 0.80 |

Missed by **dense**:
- Where are we going on January 15?
- How many nights are we staying in Busan?
- Where are we on October 20?
- Which cable car do we take in Busan?
- What day trip is on April 13?
- What do we do on April 16?

Missed by **bm25**:
- Where are we going on January 15?

Missed by **hybrid**:
- Which cable car do we take in Busan?

### Answers (`qwen2.5:1.5b-instruct`, hybrid retriever)

- Answerable questions correct: 21/24
- Unanswerable questions refused: 2/3

Wrong answers:
- Where do we fly into on January 24? -> "I don't know based on the provided document."
- Which cable car do we take in Busan? -> "I don't know based on the provided document."
- How far in advance should I book KTX tickets? -> "I don't know based on the provided document."
- Which airline do we fly from Jeju to Seoul? -> 'Fly from Jeju (CJU) to Seoul Gimpo Airport (GMP, approx. 1 hour 15 minutes) and transfer to Gangnam.'
