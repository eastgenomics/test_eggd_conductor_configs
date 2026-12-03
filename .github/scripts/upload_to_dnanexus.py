#!/usr/bin/env python3
"""
Upload a local file to DNAnexus and print its project-qualified ID.

Usage:
    upload_to_dnanexus.py FILE

Environment variables:
    DNANEXUS_API_TOKEN - DNAnexus API token
    DX_TEST_PROJECT    - project-xxx to upload to
    DX_OUTPUT_FOLDER   - folder in the project to upload to
"""
import os
import sys

import dxpy


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)

    path = sys.argv[1]
    project = os.environ["DX_TEST_PROJECT"]
    folder = os.environ["DX_OUTPUT_FOLDER"]

    dxpy.set_security_context({
        "auth_token_type": "Bearer",
        "auth_token": os.environ["DNANEXUS_API_TOKEN"],
    })

    dx_file = dxpy.upload_local_file(
        path, project=project, folder=folder, parents=True, wait_on_close=True
    )
    print(f"{project}:{dx_file.get_id()}")


if __name__ == "__main__":
    main()
