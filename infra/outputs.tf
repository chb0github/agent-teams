output "webhook_endpoint" {
  description = "Public HTTPS endpoint for Azure Bot Service"
  value       = "${aws_apigatewayv2_api.relay.api_endpoint}/api/messages"
}

output "api_hostname" {
  description = "Stable execute-api hostname"
  value       = replace(aws_apigatewayv2_api.relay.api_endpoint, "https://", "")
}

output "queue_url" {
  description = "SQS queue URL for the agent PC poller"
  value       = aws_sqs_queue.inbox.url
}

output "poller_user_name" {
  description = "Scoped IAM user for the agent PC poller"
  value       = aws_iam_user.poller.name
}
