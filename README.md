# Leapfrog

**A framework upgrade that finishes while you watch.**

Every Python team has one: the library upgrade that has been "next sprint" for a
year. Pydantic v1 to v2 is the classic. The official codemod does the mechanical
part, then stops, and what is left is hundreds of files of hand work and a red
test suite.

Leapfrog starts where the codemod stops. It runs the official `bump-pydantic`
codemod first, then sends every file that still needs work to a swarm of
parallel workers on fast open-weight models. No change is kept unless the
repo's own test suite says it is right, and the run ends with one number: how
much of your test suite passes after Leapfrog, against the codemod alone.

Status: under construction for the Fireworks Ultra-fast Buildathon (14 to 21
December 2026). The working code lands on the `dev` branch.

## License

Dual licensed under [MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE), at your option.
