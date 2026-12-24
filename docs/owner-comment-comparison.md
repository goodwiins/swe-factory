# Owner comments on a pull request (GOO-1156, GOO-1117)

The [offline comparison](../tools/owner_comment.py) runs Factory's
`pr-comment JOB FILE` dispatcher, with or without a matching `--repo`.
It has no CLI, installation or runtime import. The
[existing signer](../tools/owner-grant.py) still accepts only resolve
requests. The fixture simulates one-use comment approval, OS authentication,
GitHub and Linear. Only shared job metadata uses real signatures, with
disposable keys.

Run the [cases](../tests/owner_comment_consumer.py) in a temporary home.

```sh
./run-tests.sh "$PWD/tests/owner_comment_consumer.py"
```

A dedicated dispatcher holds the [local checkpoint](../tools/owner_checkpoint.py)
lock and uses the [signed reader](../tools/owner_consumer.py) to compare
the assigned attachment and issue with the writer's copy. The comparison
binds the original arguments, repository, PR, branch, pushed head, owner
text digest and the exact marked body. It checks the actual native prompt
and outgoing GitHub arguments. Native content checks, terminal approval,
PR ownership checks and duplicate handling still run. The fixture repeats
the signed lookup and checks GitHub's head and comments on both sides of
redemption. A changed request or an unconfirmed redemption stops the write.

A successful simulated write needs a matching comment URL and an exact
body on read-back. A timeout can leave the comment posted and the approval
spent. No automatic retry runs. A later comparison of a visible duplicate
uses the existing marker without another prompt or post.

This covers job identifiers that cannot be mistaken for PR numbers.
It assumes a protected comment file and profile, a single-threaded process
and complete, consistent GitHub replies. The lock covers cooperating local
writers only. GitHub can change between the final read and a write.
Actual provider pagination, account isolation, a comment signer and
reconciliation of uncertain writes remain outside the comparison.
