# For automation and AI agents

provocative-cli is built to be driven by scripts and agents, including small models.

1. Read the guide for your task. In this repository they are skills under `.claude/skills/`;
   on any host with the tool installed, print them:

       provocative guide health   --reference   # check GPU / InfiniBand health
       provocative guide bundle   --reference   # make, check and hand over a support bundle
       provocative guide cpu      --reference   # a CPU socket running slow: measure it, find why
       provocative guide cli                    # how to invoke it, exit codes, the RESULT line

2. Every command's last line is `RESULT: <KIND> key=value ...` (see `provocative guide cli`).
   Parse that line, not the prose above it. `--json` gives the full structure instead.
3. The tool only reads. Never reset GPUs, reboot, load kernel modules, clear counters or install
   software as a "fix" unless a human told you to.
