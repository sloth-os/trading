# Third-party notices

This file covers foreign material that is part of the source tree. Libraries are not copied into it: they are installed from the
lock files `backend/uv.lock` and `frontend/pnpm-lock.yaml` and carry their own licences.

## Common passwords (`backend/app/identity/common_passwords.txt`)

Taken from the list `passwords` in `zxcvbn/frequency_lists.py` of the Python package
[zxcvbn 4.5.0](https://pypi.org/project/zxcvbn/4.5.0/) (source archive, SHA-256
`70392c0fff39459d7f55d0211151401e79e76fcc6e2c22b61add62900359c7c1`). Changes: only entries of 8 or more characters, 11,611 of
30,000, in lower case and in their original order.

```text
MIT License

Copyright (c) 2016 Daniel Wolf

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
