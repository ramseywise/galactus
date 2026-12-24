locals {
  image  = "${aws_ecr_repository.app.repository_url}:${var.image_tag}"
  db_arn = aws_db_instance.main.master_user_secret[0].secret_arn

  # Plain settings. No secret value appears here; the DB password and the token table come in
  # through `secrets` below.
  common_env = [
    { name = "ORDER_VOICE_BACKEND", value = "aws" },
    { name = "ORDER_VOICE_REGION", value = var.region },
    { name = "ORDER_VOICE_QUEUE_URL", value = aws_sqs_queue.requests.url },
    { name = "ORDER_VOICE_BUCKET", value = aws_s3_bucket.main.bucket },
    { name = "ORDER_VOICE_SPEND_CAP_USD", value = tostring(var.spend_cap_usd) },
    { name = "ORDER_VOICE_VISIBILITY_TIMEOUT_S", value = tostring(var.visibility_timeout_seconds) },
    { name = "ORDER_VOICE_P99_PROCESSING_S", value = tostring(var.p99_processing_s) },
    { name = "ORDER_VOICE_DB_HOST", value = aws_db_instance.main.address },
    { name = "ORDER_VOICE_DB_NAME", value = "order_voice" },
    { name = "ORDER_VOICE_DB_USER", value = "order_voice" },
  ]

  db_secrets = [
    { name = "ORDER_VOICE_DB_PASSWORD", valueFrom = "${local.db_arn}:password::" },
  ]
}

resource "aws_ecs_cluster" "main" {
  name = "order-voice"
}

resource "aws_service_discovery_private_dns_namespace" "main" {
  name = "order-voice.internal"
  vpc  = aws_vpc.main.id
}

resource "aws_service_discovery_service" "mlflow" {
  name = "mlflow"

  dns_config {
    namespace_id = aws_service_discovery_private_dns_namespace.main.id

    dns_records {
      ttl  = 10
      type = "A"
    }
  }
}

resource "aws_ecs_task_definition" "worker" {
  family                   = "order-voice-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.worker_cpu
  memory                   = var.worker_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.worker.arn

  container_definitions = jsonencode([{
    name      = "worker"
    image     = local.image
    essential = true
    command   = ["worker"]
    environment = concat(local.common_env, [
      { name = "ORDER_VOICE_TIER", value = "gw-bedrock" },
      { name = "ORDER_VOICE_CATALOGUE_GROUP", value = var.catalogue_group },
      { name = "ORDER_VOICE_ASSETS_SHA256", value = var.assets_manifest_sha256 },
    ])
    secrets = local.db_secrets
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.service["worker"].name
        awslogs-region        = var.region
        awslogs-stream-prefix = "worker"
      }
    }
  }])
}

resource "aws_ecs_task_definition" "api" {
  family                   = "order-voice-api"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.api_cpu
  memory                   = var.api_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.api.arn

  container_definitions = jsonencode([{
    name         = "api"
    image        = local.image
    essential    = true
    command      = ["api"]
    portMappings = [{ containerPort = 8080, protocol = "tcp" }]
    environment  = local.common_env
    secrets = concat(local.db_secrets, [
      { name = "ORDER_VOICE_API_TOKENS", valueFrom = aws_secretsmanager_secret.api_tokens.arn },
    ])
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.service["api"].name
        awslogs-region        = var.region
        awslogs-stream-prefix = "api"
      }
    }
  }])
}

resource "aws_ecs_task_definition" "mlflow" {
  family                   = "order-voice-mlflow"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.mlflow_cpu
  memory                   = var.mlflow_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.mlflow.arn

  container_definitions = jsonencode([{
    name         = "mlflow"
    image        = var.mlflow_image
    essential    = true
    command      = ["mlflow", "server", "--host", "0.0.0.0", "--port", "5000", "--default-artifact-root", "s3://${aws_s3_bucket.main.bucket}/mlflow/"]
    portMappings = [{ containerPort = 5000, protocol = "tcp" }]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.service["mlflow"].name
        awslogs-region        = var.region
        awslogs-stream-prefix = "mlflow"
      }
    }
  }])
}

resource "aws_ecs_service" "worker" {
  name            = "worker"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.worker.arn
  desired_count   = 1
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = aws_subnet.public[*].id
    security_groups  = [aws_security_group.tasks.id]
    assign_public_ip = true
  }

  lifecycle {
    ignore_changes = [desired_count]
  }
}

# One API task only: the rate limiter is in-process, so a second task would double every limit.
resource "aws_ecs_service" "api" {
  name            = "api"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.api.arn
  desired_count   = 1
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = aws_subnet.public[*].id
    security_groups  = [aws_security_group.tasks.id]
    assign_public_ip = true
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.api.arn
    container_name   = "api"
    container_port   = 8080
  }

  depends_on = [aws_lb_listener.http]
}

resource "aws_ecs_service" "mlflow" {
  name            = "mlflow"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.mlflow.arn
  desired_count   = 1
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = aws_subnet.public[*].id
    security_groups  = [aws_security_group.tasks.id]
    assign_public_ip = true
  }

  service_registries {
    registry_arn = aws_service_discovery_service.mlflow.arn
  }
}

resource "aws_appautoscaling_target" "worker" {
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.main.name}/${aws_ecs_service.worker.name}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = 1
  max_capacity       = var.worker_max
}

resource "aws_appautoscaling_policy" "worker_queue" {
  name               = "worker-queue-depth"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.worker.service_namespace
  resource_id        = aws_appautoscaling_target.worker.resource_id
  scalable_dimension = aws_appautoscaling_target.worker.scalable_dimension

  target_tracking_scaling_policy_configuration {
    target_value = 5

    customized_metric_specification {
      namespace   = "AWS/SQS"
      metric_name = "ApproximateNumberOfMessagesVisible"
      statistic   = "Average"
      dimensions {
        name  = "QueueName"
        value = aws_sqs_queue.requests.name
      }
    }
  }
}

resource "aws_lb" "api" {
  name               = "order-voice-api"
  load_balancer_type = "application"
  internal           = false
  subnets            = aws_subnet.public[*].id
  security_groups    = [aws_security_group.alb.id]
}

resource "aws_lb_target_group" "api" {
  name        = "order-voice-api"
  port        = 8080
  protocol    = "HTTP"
  target_type = "ip"
  vpc_id      = aws_vpc.main.id

  health_check {
    path = "/health"
  }
}

# HTTP only: there is no certificate or domain in this stack. Bearer tokens cross the
# network in clear text between the allowed CIDR and the ALB. See HANDOVER.md.
resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.api.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.api.arn
  }
}
