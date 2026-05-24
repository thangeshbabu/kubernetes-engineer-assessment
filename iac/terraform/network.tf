module "vnet" {
  source  = "Azure/vnet/azurerm"
  version = "~> 4.0"

  resource_group_name = azurerm_resource_group.rg.name
  vnet_location       = azurerm_resource_group.rg.location
  vnet_name           = "vnet-aks-migration"
  address_space       = ["10.10.0.0/16"]

  use_for_each = true

  # Tier-based subnets — third octet encodes the tier (10=mgmt, 20=app, 30=edge, 40=services)
  subnet_names    = ["snet-aks-system", "snet-aks-user", "snet-ingress", "snet-private-endpoints"]
  subnet_prefixes = ["10.10.10.0/24",   "10.10.20.0/24", "10.10.30.0/24", "10.10.40.0/28"]

  # Required for private endpoints to function on the services subnet
  subnet_enforce_private_link_endpoint_network_policies = {
    "snet-private-endpoints" = false
  }

  tags = var.tags

  depends_on = [azurerm_resource_group.rg]
}

# ── NSG: Edge tier (snet-ingress) ─────────────────────────────────────────────
resource "azurerm_network_security_group" "nsg_ingress" {
  name                = "nsg-ingress"
  resource_group_name = azurerm_resource_group.rg.name
  location            = azurerm_resource_group.rg.location
  tags                = var.tags

  security_rule {
    name                       = "allow-http"
    priority                   = 100
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Tcp"
    source_port_range          = "*"
    destination_port_range     = "80"
    source_address_prefix      = "Internet"
    destination_address_prefix = "*"
  }

  security_rule {
    name                       = "allow-https"
    priority                   = 110
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Tcp"
    source_port_range          = "*"
    destination_port_range     = "443"
    source_address_prefix      = "Internet"
    destination_address_prefix = "*"
  }

  security_rule {
    name                       = "deny-all-inbound"
    priority                   = 4096
    direction                  = "Inbound"
    access                     = "Deny"
    protocol                   = "*"
    source_port_range          = "*"
    destination_port_range     = "*"
    source_address_prefix      = "*"
    destination_address_prefix = "*"
  }
}

resource "azurerm_subnet_network_security_group_association" "nsg_ingress_assoc" {
  subnet_id                 = module.vnet.vnet_subnets_name_id["snet-ingress"]
  network_security_group_id = azurerm_network_security_group.nsg_ingress.id
}

# ── NSG: Services tier (snet-private-endpoints) ───────────────────────────────
resource "azurerm_network_security_group" "nsg_pe" {
  name                = "nsg-private-endpoints"
  resource_group_name = azurerm_resource_group.rg.name
  location            = azurerm_resource_group.rg.location
  tags                = var.tags

  security_rule {
    name                       = "allow-from-aks-nodes"
    priority                   = 100
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "*"
    source_port_range          = "*"
    destination_port_range     = "*"
    source_address_prefixes    = ["10.10.10.0/24", "10.10.20.0/24"]
    destination_address_prefix = "*"
  }

  security_rule {
    name                       = "deny-all-inbound"
    priority                   = 4096
    direction                  = "Inbound"
    access                     = "Deny"
    protocol                   = "*"
    source_port_range          = "*"
    destination_port_range     = "*"
    source_address_prefix      = "*"
    destination_address_prefix = "*"
  }
}

resource "azurerm_subnet_network_security_group_association" "nsg_pe_assoc" {
  subnet_id                 = module.vnet.vnet_subnets_name_id["snet-private-endpoints"]
  network_security_group_id = azurerm_network_security_group.nsg_pe.id
}
