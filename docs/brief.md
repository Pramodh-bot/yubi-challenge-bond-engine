# Brief: Yubi Engineering Campus Challenge, Problem 1

Transcribed from the challenge PDF (VIT x Yubi). The PDF is the authoritative source.

## Problem 1: High-Precision Bond Pricing Engine

Construct a deterministic, high-throughput bond pricing engine that handles market data,
complex term-sheet conventions, day-count fractions, cash-flow schedules, price elasticity
of demand.

## Submission protocol

- Hard cutoff: Sunday, 5:00 PM IST. Commits after it are disqualified.
- Submit to the campus coordinator: full name and roll number; problem identifier and title;
  public GitHub URL; frozen commit SHA (at or before the cutoff).

## Repository layout

```
README.md      architectural execution flow and run commands
SUBMISSION.md  problem definition, approach, technical write-up (template below)
Dockerfile     production container or pinned lockfile
src/           modular codebase
tests/         unit, edge-case and invariant tests
```

## Non-negotiable technical mandates

1. One command in README.md (e.g. `make run` or `docker run`) builds and runs end-to-end on
   sample evaluation data within 3 minutes.
2. Strict dependency pinning; build must be reproducible.
3. Automated test suites demonstrating core system invariants.
4. No hardcoded logic, lookup tables or over-fitted solutions; run against out-of-sample data
   and stress workloads.
5. No pushes to the submitted branch after the cutoff.

## SUBMISSION.md template (max 800 words)

Header: problem number and title; candidate name; institution and roll number; repository
link; target commit hash (7-40 chars).

1. Problem Definition
2. Solution Approach with use case (step-by-step from the user's view; trade-offs and rationale)
3. User Interface Design (where applicable)
4. System Architecture & Technical Approach (formulation; data structures, algorithms, runtime
   primitives and why they fit the workload)
5. Invariants, Concurrency & Edge Conditions
6. Empirical Benchmarks & Performance Metrics (with environment and data assumptions)
7. Trade-Off Analysis & Scalability Limits (bottlenecks at 10x and remediation)
8. AI Assistance Audit Log (tools used; at least one real instance of flawed AI output, its
   diagnosis and fix)

## Evaluation

| Pillar | Weight |
|---|---|
| Correctness & system invariants | 35% |
| Software engineering rigor & maintainability | 25% |
| Performance optimization & quantitative depth | 20% |
| Technical defense & architectural mastery | 20% |
