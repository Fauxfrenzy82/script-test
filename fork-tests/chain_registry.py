"""Discovery-first chain registry. All EVM endpoints require chain-ID verification."""
import os
EVM_CHAINS={
"ethereum":{"id":1,"env":"MAINNET_RPC_URL","rpc":"https://cloudflare-eth.com","native":"ETH","price":"ethereum"},
"optimism":{"id":10,"env":"OPTIMISM_RPC_URL","rpc":"https://mainnet.optimism.io","native":"ETH","price":"ethereum"},
"polygon":{"id":137,"env":"POLYGON_RPC_URL","rpc":"https://polygon-bor-rpc.publicnode.com","native":"POL","price":"polygon-ecosystem-token"},
"bsc":{"id":56,"env":"BSC_RPC_URL","rpc":"https://bsc-dataseed.binance.org","native":"BNB","price":"binancecoin"},
"gnosis":{"id":100,"env":"GNOSIS_RPC_URL","rpc":"https://rpc.gnosischain.com","native":"XDAI","price":"xdai"},
"zksync":{"id":324,"env":"ZKSYNC_RPC_URL","rpc":"https://mainnet.era.zksync.io","native":"ETH","price":"ethereum"},
"polygon-zkevm":{"id":1101,"env":"POLYGON_ZKEVM_RPC_URL","rpc":"https://zkevm-rpc.com","native":"ETH","price":"ethereum"},
"base":{"id":8453,"env":"BASE_RPC_URL","rpc":"https://mainnet.base.org","native":"ETH","price":"ethereum"},
"arbitrum":{"id":42161,"env":"ARBITRUM_RPC_URL","rpc":"https://arb1.arbitrum.io/rpc","native":"ETH","price":"ethereum"},
"avalanche":{"id":43114,"env":"AVALANCHE_RPC_URL","rpc":"https://api.avax.network/ext/bc/C/rpc","native":"AVAX","price":"avalanche-2"},
"celo":{"id":42220,"env":"CELO_RPC_URL","rpc":"https://forno.celo.org","native":"CELO","price":"celo"},
"mantle":{"id":5000,"env":"MANTLE_RPC_URL","rpc":"https://rpc.mantle.xyz","native":"MNT","price":"mantle"},
"linea":{"id":59144,"env":"LINEA_RPC_URL","rpc":"https://rpc.linea.build","native":"ETH","price":"ethereum"},
"scroll":{"id":534352,"env":"SCROLL_RPC_URL","rpc":"https://rpc.scroll.io","native":"ETH","price":"ethereum"},
"opbnb":{"id":204,"env":"OPBNB_RPC_URL","rpc":"https://opbnb-mainnet-rpc.bnbchain.org","native":"BNB","price":"binancecoin"},
"sonic":{"id":146,"env":"SONIC_RPC_URL","rpc":"https://rpc.soniclabs.com","native":"S","price":"sonic-3"},
"unichain":{"id":130,"env":"UNICHAIN_RPC_URL","rpc":"https://mainnet.unichain.org","native":"ETH","price":"ethereum"},
"blast":{"id":81457,"env":"BLAST_RPC_URL","rpc":"https://rpc.blast.io","native":"ETH","price":"ethereum"},
"mode":{"id":34443,"env":"MODE_RPC_URL","rpc":"https://mainnet.mode.network","native":"ETH","price":"ethereum"},
"worldchain":{"id":480,"env":"WORLDCHAIN_RPC_URL","rpc":"https://worldchain-mainnet.g.alchemy.com/public","native":"ETH","price":"ethereum"},
"berachain":{"id":80094,"env":"BERACHAIN_RPC_URL","rpc":"https://berachain-rpc.publicnode.com","native":"BERA","price":"berachain-bera"},
"ink":{"id":57073,"env":"INK_RPC_URL","rpc":"https://rpc-gel.inkonchain.com","native":"ETH","price":"ethereum"}}
NON_EVM_NETWORKS={"solana":"SOL","sui":"SUI","aptos":"APT","sei":"SEI","near":"NEAR","ton":"TON","cosmos":"ATOM","hyperliquid":"HYPE"}
def rpc_url(chain):
 c=EVM_CHAINS[chain];return os.getenv(c["env"]) or c["rpc"]
