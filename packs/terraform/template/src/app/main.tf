variable "name" {
  type        = string
  description = "Who to greet."
}

output "greeting" {
  description = "A readiness marker."
  value       = "hello, ${var.name}"
}
