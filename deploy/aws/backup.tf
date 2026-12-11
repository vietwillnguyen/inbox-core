# The demo's backups: one private bucket in the project's region, and an
# instance-role policy that may put, get and list under its backup prefix only.
#
# A backup holds visitors' and volunteers' conversations and the demo's
# generated secrets, so the bucket blocks every kind of public access, encrypts
# every object (SSE-S3), refuses plain HTTP and keeps old versions of an object
# the instance overwrites for a while. Backups expire after
# backup_retention_days: the lifecycle rule is the only thing that deletes them,
# since the instance role has no delete permission (docs/aws.md#backups).
#
# Nothing here changes the instance or its user data; a running instance is set
# up for backups in place (the backup_setup output). backups_from_first_boot
# puts the same setup into the user data, for the next instance.

locals {
  backup_bucket = "${var.name}-backups-${data.aws_caller_identity.current.account_id}"
  backup_prefix = var.backup_prefix
}

# Access logging, replication and event notifications are left out on purpose:
# one writer (the instance), one region, and nothing that reacts to a backup.
resource "aws_s3_bucket" "backups" {
  #checkov:skip=CKV_AWS_18:access logs for a bucket one instance writes to would cost more than they tell
  #checkov:skip=CKV_AWS_144:the project allows one region only; replication elsewhere is not possible
  #checkov:skip=CKV2_AWS_62:nothing reacts to a new backup
  #checkov:skip=CKV_AWS_145:SSE-S3 is enough here; a customer key costs a dollar a month and adds a key policy to keep

  bucket = local.backup_bucket

  # terraform destroy stops at a bucket that still holds backups, rather than
  # deleting them with everything else (docs/aws.md#teardown).
  force_destroy = false
}

resource "aws_s3_bucket_public_access_block" "backups" {
  bucket                  = aws_s3_bucket.backups.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "backups" {
  bucket = aws_s3_bucket.backups.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
    bucket_key_enabled = true
  }
}

# The instance may write a backup's name again (a retry does); the version it
# replaces is kept, so an instance that went wrong cannot wipe the backups by
# overwriting them.
resource "aws_s3_bucket_versioning" "backups" {
  bucket = aws_s3_bucket.backups.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id

  # A backup expires backup_retention_days after it is made, and the expired
  # (or overwritten) version is removed backup_noncurrent_days later: no
  # backup outlives their sum.
  rule {
    id     = "expire-backups"
    status = "Enabled"
    filter {}

    expiration {
      days = var.backup_retention_days
    }
    noncurrent_version_expiration {
      noncurrent_days = var.backup_noncurrent_days
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }

  # The delete markers expiry leaves behind, once nothing is under them.
  rule {
    id     = "remove-expired-delete-markers"
    status = "Enabled"
    filter {}

    expiration {
      expired_object_delete_marker = true
    }
  }

  depends_on = [aws_s3_bucket_versioning.backups]
}

resource "aws_s3_bucket_policy" "backups" {
  bucket = aws_s3_bucket.backups.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.backups.arn, "${aws_s3_bucket.backups.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })

  depends_on = [aws_s3_bucket_public_access_block.backups]
}

# The instance role: write a backup (and abandon a failed upload), read one back
# to restore it, and list the names, all under the prefix. No delete, no other
# bucket, no bucket settings.
resource "aws_iam_role_policy" "backups" {
  name = "write-demo-backups"
  role = aws_iam_role.instance.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "PutAndGetTheDemoBackups"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:GetObject", "s3:AbortMultipartUpload"]
        Resource = ["${aws_s3_bucket.backups.arn}/${local.backup_prefix}/*"]
      },
      {
        Sid       = "ListTheDemoBackups"
        Effect    = "Allow"
        Action    = ["s3:ListBucket"]
        Resource  = [aws_s3_bucket.backups.arn]
        Condition = { StringLike = { "s3:prefix" = ["${local.backup_prefix}/*"] } }
      },
    ]
  })
}
