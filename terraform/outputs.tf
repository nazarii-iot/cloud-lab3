output "api_url" {
  description = "Public HTTP API base URL."
  value       = aws_apigatewayv2_api.http.api_endpoint
}
output "ingest_url" {
  value = "${aws_apigatewayv2_api.http.api_endpoint}/measurements"
}
output "api_key" {
  value     = random_password.api_key.result
  sensitive = true
}
output "queue_url" {
  value = aws_sqs_queue.main.url
}
output "dlq_url" {
  value = aws_sqs_queue.dlq.url
}
output "raw_table" {
  value = aws_dynamodb_table.raw.name
}
output "image_bucket" {
  value = aws_s3_bucket.images.bucket
}
output "db_cluster_arn" {
  value = aws_cloudformation_stack.db.outputs["ClusterArn"]
}
output "db_cluster_identifier" {
  value = aws_cloudformation_stack.db.outputs["Identifier"]
}
output "db_host" {
  value = aws_cloudformation_stack.db.outputs["Host"]
}
output "db_port" {
  value = aws_cloudformation_stack.db.outputs["Port"]
}
output "db_user" {
  value = local.db_user
}
output "db_name" {
  value = local.db_name
}
output "processor_log_group" {
  value = aws_cloudwatch_log_group.lambda["processor"].name
}
