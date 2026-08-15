# HydraScope
Code graphs for IDE assistants

HydraScope now includes a minimal HydraDB-style code graph builder that:

- indexes files and symbols,
- links imports and call chains,
- tracks type definitions and function return types,
- connects startup files to config files,
- connects source files to likely tests,
- serves query-time context via graph traversal instead of pure similarity.
