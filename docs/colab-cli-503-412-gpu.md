# Google Colab CLI: HTTP 503 and 412 on L4, G4 and A100

`colab new --gpu L4` in `google-colab-cli` fails after about 30 seconds with `Backend returned HTTP 503`, while the Colab website connects to the same GPU. Users report the same for G4, A100 and H100. A second attempt may then fail with `Allocation refused (precondition failed)`, HTTP 412. Both come from how the CLI creates machines. The fix is to create them through the Colab API.

Checked with `google-colab-cli` 0.8.1, the latest version on 30 December 2026.

## `Backend returned HTTP 503`

**Cause.** The CLI sends one blocking request (`POST /tun/m/assign`), which is cut at about 30 seconds. L4 and A100 can take longer: in our tests, 29 to 35 seconds. T4 and CPU took 5 to 7. Reports: [#273](https://github.com/googlecolab/google-colab-cli/issues/273), [#282](https://github.com/googlecolab/google-colab-cli/issues/282), [#292](https://github.com/googlecolab/google-colab-cli/issues/292), [#398](https://github.com/googlecolab/google-colab-cli/issues/398).

**Check first: the terms of service.** On an account that never opened Colab in a browser, the same 503 can mean that the terms were not accepted. Two users fixed it by accepting them once at [colab.research.google.com](https://colab.research.google.com) ([#273](https://github.com/googlecolab/google-colab-cli/issues/273)).

**Fix.** Create the machine with the [Colab API](colab-api-create-gpu-runtime.md), where creation is an operation you poll. colab-agent-mcp does it for you after `colab-agent project <project-id>`.

**Workaround without the API.** Connect the GPU in the Colab website. The CLI 0.8.1 has no command to use a machine it did not create, but colab-agent-mcp does (`machine` with `action=attach`).

**Does `--public-api` help?** Not in 0.8.1. It changes how machines are listed, not how they are created. An open pull request, [#260](https://github.com/googlecolab/google-colab-cli/pull/260), adds creation.

## `Allocation refused (precondition failed)`, HTTP 412

**Cause.** Usually the account already has a GPU machine. It may be one you never saw start: a request that ended in 503 can leave a machine running and using compute units ([#398](https://github.com/googlecolab/google-colab-cli/issues/398)).

**Fix.** Run `colab sessions`. Entries marked `[?]` are unknown to that CLI. Stop them in the Colab website before you ask for another GPU.

## `NO_RUNTIMES`, `resource_exhausted`

**Cause.** Google has no free machine of that type right now. Your account and setup are fine.

**Fix.** Use another GPU or try again later.

## Account blocked for "suspected abusive activity"

**Cause.** Two paid users reported blocks after the CLI or their scripts retried machine creation ([colabtools #6594](https://github.com/googlecolab/colabtools/issues/6594), [#6598](https://github.com/googlecolab/colabtools/issues/6598)).

**Prevention.** Do not retry creation in a loop. The CLI itself retries 503 up to 3 times by default. Set `COLAB_CLI_ASSIGN_RETRIES=0` to turn that off: the number counts retries, so `1` still sends two requests. colab-agent-mcp sets it to `0`.
