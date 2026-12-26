"""Shared runtime of the IVECO platform mock-up.

One module per IVECO Shared / Dedicated Service the components talk to, each with an Azure backend
and an in-process backend for offline tests (selected by environment, never by code changes):

  config      platform wiring (config/platform.yaml)        secrets    Key Vault (Managed Identity)
  queue       Service Bus                                   tables     Table Storage
  blobstore   Blob Storage                                  telemetry  Application Insights + audit
  auth        function keys, Entra-style tokens, API keys   llm        LLM Engine Adapter (LiteLLM)
  translator  Azure Translator                              http       calls between Function Apps
  host        the "Function host": runs one Function App (HTTP + queue + timer triggers) per container
"""
