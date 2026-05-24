terraform {
  required_version = ">= 1.5"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = ">= 3.106.1, < 4.0.0"
    }
    helm = {
      source  = "hashicorp/helm"
      version = "~> 2.0"
    }
  }
}

provider "azurerm" {
  features {
    key_vault {
      purge_soft_delete_on_destroy    = true
      recover_soft_deleted_key_vaults = true
    }
  }
  # subscription_id and tenant_id are resolved from the active `az login` session
  # or from ARM_SUBSCRIPTION_ID / ARM_TENANT_ID environment variables.
}

data "azurerm_client_config" "current" {}

resource "azurerm_resource_group" "rg" {
  name     = var.resource_group_name
  location = var.location
  tags     = var.tags
}

module "aks" {
  source  = "Azure/aks/azurerm"
  version = "~> 9.0"

  resource_group_name = azurerm_resource_group.rg.name
  location            = azurerm_resource_group.rg.location
  prefix              = "migration"
  cluster_name        = var.cluster_name
  kubernetes_version  = var.kubernetes_version

  
  sku_tier = "Free"

  agents_pool_name             = "system"
  agents_size                  = var.vm_size
  temporary_name_for_rotation  = "tmprot"
  os_disk_size_gb       = 30
  enable_auto_scaling   = true
  agents_min_count      = 1
  agents_max_count      = 2
  vnet_subnet_id        = module.vnet.vnet_subnets_name_id["snet-aks-system"]

  
  
  network_plugin      = "azure"
  network_plugin_mode = "overlay"
  ebpf_data_plane     = "cilium"

  
  node_pools = {
    workload = {
      name                = "workload"
      vm_size             = var.vm_size
      os_disk_size_gb     = 30
      mode                = "User"
      enable_auto_scaling = true
      min_count           = 1
      max_count           = 2
      vnet_subnet_id      = module.vnet.vnet_subnets_name_id["snet-aks-user"]
    }
  }

  role_based_access_control_enabled = true
  rbac_aad_managed                  = true

  oidc_issuer_enabled                = true
  workload_identity_enabled          = true
  key_vault_secrets_provider_enabled = true

  identity_type = "SystemAssigned"

  tags = var.tags

  depends_on = [azurerm_resource_group.rg, module.vnet]
}

resource "azurerm_container_registry" "acr" {
  name                = var.acr_name
  resource_group_name = azurerm_resource_group.rg.name
  location            = azurerm_resource_group.rg.location
  sku                 = "Basic"
  admin_enabled       = false  
  tags                = var.tags
}


resource "azurerm_role_assignment" "aks_acr_pull" {
  principal_id                     = module.aks.kubelet_identity[0].object_id
  role_definition_name             = "AcrPull"
  scope                            = azurerm_container_registry.acr.id
  skip_service_principal_aad_check = true
}

resource "azurerm_key_vault" "kv" {
  name                      = var.key_vault_name
  resource_group_name       = azurerm_resource_group.rg.name
  location                  = azurerm_resource_group.rg.location
  tenant_id                 = data.azurerm_client_config.current.tenant_id
  sku_name                  = "standard"
  enable_rbac_authorization = true   
  soft_delete_retention_days = 7     
  purge_protection_enabled  = false  
  tags                      = var.tags
}
