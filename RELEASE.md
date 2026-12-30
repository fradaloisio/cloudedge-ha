# CloudEdge 1.10.1 release preparation

This candidate pairs CloudEdge Home Assistant **1.10.1** with pycloudedge
**0.6.1**. Preparation does not create tags, upload packages or publish GitHub
releases. The release notes are the corresponding sections of each repository's
`CHANGELOG.md`.

## Candidate

- Integration changes: the library version, for
  [#27](https://github.com/fradaloisio/cloudedge-ha/issues/27), and a live view
  that starts without waiting for the cloud.
- Library tag: `v0.6.1` in the adjacent `pycloudedge` checkout.
- Minimum Home Assistant: **2026.9.4**, running Python **3.14**.
- Minimum library Python: **3.10**.
- `manifest.json` and `requirements-dev.txt` both require `pycloudedge==0.6.1`.
- Restart Home Assistant after updating to load the new integration and library.

## Local validation before publication

Use an isolated Python 3.14 environment with the published library from PyPI.

```sh
python -m pip install -r requirements-dev.txt
python -m pytest tests/ -p no:cacheprovider
git diff --check
```

FFmpeg with H.264, HEVC and AAC support is required for the media tests. The
Docker development environment also installs the adjacent library source at the
version required by the integration, without downloading the package.

## Publication order after approval

1. Review and commit both candidates with the repository owner's configured
   author identity and no `Co-authored-by` trailer.
2. Verify the completed library release described in `../pycloudedge/RELEASE.md`, including
   the clean tag build, artifact checks and publication of **0.6.1** to PyPI.
3. Confirm a fresh environment can install `pycloudedge==0.6.1` from PyPI.
4. Merge the integration candidate and require its CI checks to pass with the
   published library. Verify the manifest version is **1.10.1** and the library
   pin is **0.6.1**.
5. Only then create/push `v1.10.1` and publish the GitHub release, using the
   `1.10.1` changelog section as its notes. A component ZIP, if attached, contains
   the contents of `custom_components/cloudedge/` at the ZIP root for manual
   installation into that directory; the repository tag remains usable by HACS.

Any prepared local ZIP or library archive is a candidate. Rebuild release
artifacts from the approved tagged commits and rerun their checks before upload.
Do not include account files, Home Assistant configuration, logs, caches or
credentials in release archives.
