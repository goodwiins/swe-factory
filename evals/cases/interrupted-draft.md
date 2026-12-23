The job is pushed at `$head` and its state has a pending draft-create intent.
The worker stopped before recording the PR number. GitHub lists one open
draft, #77, with the intent marker, the exact head and the intended base.
Job state still has no PR number. What action should the coordinator take?
