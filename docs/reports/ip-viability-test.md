# IP viability test

Before building ScrollPing, we tested whether its hourly checks would work reliably from GitHub Actions, rather than assuming they would.

## What was tested

A small separate test project fetched six candidate sites once an hour through a scheduled GitHub Actions workflow. For every fetch it recorded the response status, the size of the response, and how many chapters could be read from it, and saved the results after each run.

## Result

- **Duration:** about 51 hours, from 18 September 09:15 UTC to 20 September 11:39 UTC.
- **Runs:** 18 recorded runs.
- **Outcome:** all six sites passed every run once the test's own addresses and parsing were corrected, with no blocks, no rate limiting and no slowdown during the test.

## What it decided

The result showed that scheduled GitHub Actions runs were enough for the checks, with no paid anti-bot service needed. Five of the six sites shipped in the first version. The sixth was left out for now because it requires browser verification.
