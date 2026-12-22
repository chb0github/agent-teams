terraform {
  required_version = ">= 1.5.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.4"
    }
  }
}

variable "aws_region" {
  type    = string
  default = "us-east-1"
}

variable "project_name" {
  type    = string
  default = "agent-teams"
}

provider "aws" {
  region = var.aws_region
}

resource "aws_sqs_queue" "inbox" {
  name                       = "${var.project_name}-inbox"
  sqs_managed_sse_enabled    = true
  message_retention_seconds  = 3600
  visibility_timeout_seconds = 30
  receive_wait_time_seconds  = 20
}

data "archive_file" "relay_zip" {
  type        = "zip"
  source_file = "${path.module}/relay.py"
  output_path = "${path.module}/relay.zip"
}

resource "aws_iam_role" "relay_lambda" {
  name = "${var.project_name}-relay-lambda"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "relay_lambda_sqs" {
  name = "send-to-inbox"
  role = aws_iam_role.relay_lambda.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["sqs:SendMessage"]
      Resource = aws_sqs_queue.inbox.arn
    }]
  })
}

resource "aws_lambda_function" "relay" {
  function_name    = "${var.project_name}-relay"
  role             = aws_iam_role.relay_lambda.arn
  handler          = "relay.handler"
  runtime          = "python3.12"
  filename         = data.archive_file.relay_zip.output_path
  source_code_hash = data.archive_file.relay_zip.output_base64sha256
  timeout          = 10
  memory_size      = 128

  environment {
    variables = {
      QUEUE_URL = aws_sqs_queue.inbox.url
    }
  }
}

resource "aws_apigatewayv2_api" "relay" {
  name          = "${var.project_name}-relay"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "relay" {
  api_id                 = aws_apigatewayv2_api.relay.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.relay.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "messages" {
  api_id    = aws_apigatewayv2_api.relay.id
  route_key = "POST /api/messages"
  target    = "integrations/${aws_apigatewayv2_integration.relay.id}"
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.relay.id
  name        = "$default"
  auto_deploy = true

  default_route_settings {
    throttling_rate_limit  = 10
    throttling_burst_limit = 20
  }
}

resource "aws_lambda_permission" "apigw" {
  statement_id  = "AllowAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.relay.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.relay.execution_arn}/*/*/api/messages"
}

resource "aws_iam_user" "poller" {
  name = "${var.project_name}-poller"
}

resource "aws_iam_user_policy" "poller_sqs" {
  name = "poll-inbox-only"
  user = aws_iam_user.poller.name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "sqs:ReceiveMessage",
        "sqs:DeleteMessage",
        "sqs:GetQueueAttributes",
      ]
      Resource = aws_sqs_queue.inbox.arn
    }]
  })
}
