# Launcher performance diagnostics

Launch the app with \`--perf\` to record a bounded trace locally. The source command
is \`python main.py --perf\`. The packaged executable accepts the same option.
To choose an existing writable folder and output filename, pass
\`--perf=path/to/trace.jsonl\` as one argument.

Close Wisc normally to save the trace. Without a custom path, look for
\`wisc-performance-<pid>.jsonl\` in your system temporary directory. The trace
records recent timings and memory samples. It contains operation names rather
than search text, provider URLs, account data, or artwork paths.

For a comparison, keep the window size, display scale, and data the same:

1. Start Wisc and open Modpacks for the first time.
2. Scroll, switch between Mods and Library, and repeat the switches.
3. Change the Home profile and resize the window.

\`ui.stall\` records a gap of 50 ms or more between UI timer callbacks.
\`navigation.capture\`, \`navigation.animation_paint\`, \`image.fetch\`,
and \`image.load\` help locate expensive work around a stall. Compare the
longest delays and check that repeated navigation settles at a stable memory
level. On Windows, \`private_bytes\` is private committed memory per launcher
process, including the font helper when present. \`known_buffers\` provides
details on specific caches and surfaces already included in process memory.
