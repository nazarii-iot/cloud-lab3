locals {
  handlers = {
    ingest    = { timeout = 10, memory = 256 }
    processor = { timeout = 30, memory = 512 }
    history   = { timeout = 28, memory = 256 }
    upload    = { timeout = 10, memory = 256 }
  }
  db_env = {
    DB_HOST = aws_cloudformation_stack.db.outputs["Host"]
    DB_PORT = aws_cloudformation_stack.db.outputs["Port"]
    DB_USER = local.db_user
    DB_NAME = local.db_name
  }
  api_env = { API_KEY = random_password.api_key.result }
  function_env = {
    ingest = merge(local.api_env, { QUEUE_URL = aws_sqs_queue.main.url })
    processor = merge(local.db_env, {
      RAW_TABLE    = aws_dynamodb_table.raw.name
      IMAGE_BUCKET = aws_s3_bucket.images.id
    })
    history = merge(local.api_env, local.db_env, {
      RAW_TABLE    = aws_dynamodb_table.raw.name
      IMAGE_BUCKET = aws_s3_bucket.images.id
    })
    upload = merge(local.api_env, { IMAGE_BUCKET = aws_s3_bucket.images.id })
  }
  database_permissions = [{
    Effect   = "Allow"
    Action   = ["rds-db:connect"]
    Resource = "arn:aws:rds-db:eu-north-1:${data.aws_caller_identity.current.account_id}:dbuser:${aws_cloudformation_stack.db.outputs["ResourceId"]}/${local.db_user}"
  }]
  function_permissions = {
    ingest = [
      { Effect = "Allow", Action = ["sqs:SendMessage"], Resource = aws_sqs_queue.main.arn }
    ]
    processor = concat(local.database_permissions, [
      { Effect = "Allow", Action = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"], Resource = aws_sqs_queue.main.arn },
      { Effect = "Allow", Action = ["dynamodb:PutItem", "dynamodb:GetItem"], Resource = aws_dynamodb_table.raw.arn },
      { Effect = "Allow", Action = ["s3:GetObject"], Resource = "${aws_s3_bucket.images.arn}/camera/*" }
    ])
    history = concat(local.database_permissions, [
      { Effect = "Allow", Action = ["dynamodb:Query"], Resource = aws_dynamodb_table.raw.arn },
      { Effect = "Allow", Action = ["s3:GetObject"], Resource = "${aws_s3_bucket.images.arn}/camera/*" }
    ])
    upload = [
      { Effect = "Allow", Action = ["s3:PutObject"], Resource = "${aws_s3_bucket.images.arn}/camera/*" }
    ]
  }
}

# One source bundle, four handlers, separate IAM roles.
data "archive_file" "functions" {
  type        = "zip"
  source_dir  = "${path.module}/../.build/functions"
  output_path = "${path.module}/functions.zip"
  excludes    = ["__pycache__", "*.pyc"]
}

resource "aws_cloudwatch_log_group" "lambda" {
  for_each          = local.handlers
  name              = "/aws/lambda/${local.name}-${each.key}"
  retention_in_days = 7
}

resource "aws_iam_role" "lambda" {
  for_each = local.handlers
  name     = "${local.name}-${each.key}-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "lambda" {
  for_each = local.handlers
  name     = "${local.name}-${each.key}-permissions"
  role     = aws_iam_role.lambda[each.key].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${aws_cloudwatch_log_group.lambda[each.key].arn}:*" }
    ], local.function_permissions[each.key])
  })
}

resource "aws_lambda_function" "lambda" {
  for_each                       = local.handlers
  function_name                  = "${local.name}-${each.key}"
  role                           = aws_iam_role.lambda[each.key].arn
  handler                        = "${each.key}.handler"
  runtime                        = "python3.13"
  filename                       = data.archive_file.functions.output_path
  source_code_hash               = data.archive_file.functions.output_base64sha256
  timeout                        = each.value.timeout
  memory_size                    = each.value.memory
  environment {
    variables = local.function_env[each.key]
  }
  depends_on = [aws_iam_role_policy.lambda, aws_cloudwatch_log_group.lambda]
}

# Schema is created automatically by Terraform, after the writer becomes available.
resource "aws_lambda_invocation" "schema" {
  function_name = aws_lambda_function.lambda["processor"].function_name
  input         = jsonencode({ action = "init_schema" })
  triggers = {
    code    = data.archive_file.functions.output_base64sha256
    cluster = aws_cloudformation_stack.db.outputs["ResourceId"]
  }
  depends_on = [aws_cloudformation_stack.db, aws_iam_role_policy.lambda]
}

resource "aws_lambda_event_source_mapping" "sqs" {
  event_source_arn                   = aws_sqs_queue.main.arn
  function_name                      = aws_lambda_function.lambda["processor"].arn
  batch_size                         = 100
  maximum_batching_window_in_seconds = 1
  function_response_types            = ["ReportBatchItemFailures"]
  scaling_config {
    maximum_concurrency = 4
  }
  depends_on = [aws_lambda_invocation.schema, aws_iam_role_policy.lambda, aws_sqs_queue_redrive_allow_policy.dlq]
}
