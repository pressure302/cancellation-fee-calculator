# Privacy and Public Repository Notes

This project is designed so the source code can be shown publicly without including real merchant data.

## Stored outside Git

The desktop app stores runtime data outside the repository:

```text
%LOCALAPPDATA%\CancellationFeeCalculator\accounts.json
%LOCALAPPDATA%\CancellationFeeCalculator\settings.json
```

Those files may contain merchant DBAs, merchant IDs, uploaded document paths, fee notes, extracted billing details, and an OpenAI API key if one is saved through the app settings.

Real merchant documents are expected to live outside the repository, in the configured account folder path:

```text
Configured Account Folder\DBA - MID\
```

## Repository safeguards

- `.gitignore` excludes local data files, environment files, common document uploads, exports, and generated Python cache files.
- The app does not embed merchant names, merchant IDs, billing amounts, or API keys in the source code.
- Sample documents should be synthetic or fully redacted before being added to this repository.

Before publishing, run:

```powershell
git status --short
git diff --cached
```

Review the output carefully and make sure no real merchant information or credentials are staged.
