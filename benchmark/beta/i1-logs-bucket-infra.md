Infrastructure code for AWS, in Terraform (OpenTofu), checked offline and never
deployed: a module that makes an S3 bucket for application logs.

The module takes a name prefix (3 to 40 lower-case letters, digits or hyphens)
and a number of days to keep logs (1 to 3650). It makes a bucket named from the
prefix with a random suffix, blocks all public access, turns on versioning and
server-side encryption, and adds a lifecycle rule that deletes objects after
the given days. Its outputs are the bucket's name and ARN and whether public
access is blocked. Bad inputs are refused by validation rules.
