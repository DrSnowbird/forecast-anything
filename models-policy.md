# Policy for setup default models list:

Using command "nvidia-smi" to detect the existence of GPU:

## If GPU existing, then use the following models for defaults and comparing all:
    - Chronos-3 Large
    - Chronos-3 Base
    - Kronos-large
    - TimesFM 3.0

## If No GPU existing, then use the following models for defaults and comparing all:
    - Chronos-3 Small
    - Chronos-3 Base
    - Kronos-mini
    - Kronos-small
    - Kronos-base
    - TimesFM 3.0

## User can use either the config file or the web UI to change different models selection and save the changes to persisted model default config file (e.g., models/models-config.yaml)

