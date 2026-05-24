output "vnet_id" {
  value = module.vnet.vnet_id
}

output "vnet_subnets" {
  value = module.vnet.vnet_subnets_name_id
}

output "resource_group_name" {
  value = azurerm_resource_group.rg.name
}

output "cluster_name" {
  value = module.aks.aks_name
}

output "kube_config" {
  value     = module.aks.kube_config_raw
  sensitive = true
}

output "oidc_issuer_url" {
  value = module.aks.oidc_issuer_url
}


output "acr_login_server" {
  value = azurerm_container_registry.acr.login_server
}

output "get_credentials_command" {
  value = "az aks get-credentials --resource-group ${azurerm_resource_group.rg.name} --name ${module.aks.aks_name}"
}
