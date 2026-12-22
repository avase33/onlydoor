# Run it on every pull request

This workflow makes a plan, checks it, and writes the result as a comment. The job fails when there is a hole.

```yaml
name: onlydoor
on: pull_request

permissions:
  contents: read
  pull-requests: write
  id-token: write          # only if you sign in to AWS with OIDC

jobs:
  routes:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: hashicorp/setup-terraform@v3
        with:
          terraform_wrapper: false      # the wrapper adds text to the JSON output
      # sign in to AWS here, with a read-only role

      - run: |
          terraform init -input=false
          terraform plan -input=false -out plan.bin
          terraform show -json plan.bin > plan.json

      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"
      - run: pip install git+https://github.com/avase33/onlydoor

      - name: check routes
        run: onlydoor plan.json --policy onlydoor.yaml --format markdown --out result.md

      - name: comment
        if: always() && hashFiles('result.md') != ''
        run: gh pr comment ${{ github.event.number }} --edit-last --create-if-none --body-file result.md
        env:
          GH_TOKEN: ${{ github.token }}
```

Good to know:

- Plan files can contain passwords. This workflow never uploads `plan.json`, and the comment holds only resource names, ports and address ranges.
  On a public repository even those may be more than you want to share, so leave the comment step out there.
- Pull requests from forks do not get secrets, so the plan step will not work for them. Do not switch to `pull_request_target` to get around that:
  it would run a stranger's Terraform with your credentials.
- Keep `onlydoor.yaml` under code owners. Whoever can edit it can declare a new door.
- Pin the install to a commit (`...onlydoor@<commit>`) so that a change here cannot surprise you.
- Start without `--strict`, read the blind spots, then decide.
