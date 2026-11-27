# Express is required for AWS Free Plan. CloudFormation exposes the RDS API
# flag and manages deletion of the automatically created writer as well.
# The complete template is declared here and managed by Terraform.
resource "aws_cloudformation_stack" "db" {
  name               = "${local.name}-aurora-express"
  on_failure         = "DELETE"
  timeout_in_minutes = 25
  template_body = jsonencode({
    AWSTemplateFormatVersion = "2010-09-09"
    Resources = {
      Database = {
        Type                = "AWS::RDS::DBCluster"
        DeletionPolicy      = "Delete"
        UpdateReplacePolicy = "Delete"
        Properties = {
          DBClusterIdentifier     = "${local.name}-postgres"
          Engine                  = "aurora-postgresql"
          WithExpressConfiguration = true
          ServerlessV2ScalingConfiguration = {
            MinCapacity           = 0
            MaxCapacity           = 2
            SecondsUntilAutoPause = 300
          }
          Tags = [{ Key = "Project", Value = "cloud-lab3" }]
        }
      }
    }
    Outputs = {
      ClusterArn = { Value = { "Fn::GetAtt" = ["Database", "DBClusterArn"] } }
      ResourceId = { Value = { "Fn::GetAtt" = ["Database", "DBClusterResourceId"] } }
      Host       = { Value = { "Fn::GetAtt" = ["Database", "Endpoint.Address"] } }
      Port       = { Value = { "Fn::GetAtt" = ["Database", "Endpoint.Port"] } }
      Identifier = { Value = { Ref = "Database" } }
    }
  })
}

resource "aws_dynamodb_table" "raw" {
  name         = "${local.name}-raw"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "sensor_id"
  range_key    = "measured_at"
  attribute {
    name = "sensor_id"
    type = "S"
  }
  attribute {
    name = "measured_at"
    type = "S"
  }
}

resource "aws_s3_bucket" "images" {
  bucket        = "${local.name}-${data.aws_caller_identity.current.account_id}-${random_id.bucket.hex}"
  force_destroy = true # Demo bucket only; delete images at terraform destroy.
}

resource "aws_s3_bucket_public_access_block" "images" {
  bucket                  = aws_s3_bucket.images.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "images" {
  bucket = aws_s3_bucket.images.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_policy" "images" {
  bucket = aws_s3_bucket.images.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "RequireTLS"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [aws_s3_bucket.images.arn, "${aws_s3_bucket.images.arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        Sid       = "RequireCreateOnlyCameraUploads"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:PutObject"
        Resource  = "${aws_s3_bucket.images.arn}/camera/*"
        Condition = { StringNotEquals = { "s3:if-none-match" = "*" } }
      }
    ]
  })
}
