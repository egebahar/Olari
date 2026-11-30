HyperAgent DEX | Uniswap V3

Bu modül HyperAgent'e Ethereum mainnet üzerinde rota taraması ve
maliyet sonrası kâr filtresi ekler. Python 3.10+ yeterlidir.

    python scan.py
    python verify_scan.py scan_1.json scan_2.json

İlk komut halka açık RPC üzerinden yeni bir tarama yapar ve JSON
çıktısını ekrana yazar. --rpc ile başka bir Ethereum RPC seçilebilir.
İkinci komut kaydedilmiş raporların rota ve maliyet hesaplarını denetler.

Tarama
- WETH ile başlayıp WETH ile biten iki veya üç havuzlu rotalar.
- Ara varlıklar USDC, USDT ve DAI. Ücret kademeleri 100, 500, 3000.
- Aynı havuz bir rotada iki kez kullanılmaz. Quoter önceki adımın havuz
  durumundaki değişikliğini sonraki adıma taşımaz.
- Havuzlar kanonik V3 fabrika tarafından doğrulanır. Tüm teklifler aynı
  blok hash'inde QuoterV2 ile hesaplanır. Tarama sonunda blok kontrol edilir.
- Varsayılan 0,01 ve 0,10 WETH giriş. Eşik 0,0001 WETH hedef kâr.
  Komisyon, havuz etkisi ve fiyat teklifinde zaten yer alır.
- Gaz bütçesi 500.000 × (2 × blok taban ücreti + 1 gwei öncelik ücreti).
  Ek maliyet varsa --extra-cost-wei ile eklenir. Giriş ve hedef kâr da wei
  cinsindedir. Gaz ETH ve çıktı WETH olduğundan aynı birim kullanılır.
- Minimum çıktı, teklif üzerinden 30 baz puan toleransla hesaplanan çıktı
  ile giriş + toplam maliyet bütçesi + hedef kâr değerlerinin büyüğüdür.
  Teklif bu tabanın altındaysa rota elenir.

Sonuç
26512349 ve 26512351 numaralı bloklarda toplam 720 teklif alındı.
720 teklif de gaz bütçesi düşülmeden önce bile giriş tutarının altındaydı.
Bütçe sonrası en iyi sonuç sırasıyla -0,00054903 ve -0,00055083 WETH oldu.
İki taramada da örneklenen blok, tarama bitimine kadar güncelliğini yitirdi.
Bunlar iki blok ve sınırlı rota evrenine ait ölçümlerdir.

Uygulama sınırı
Tarayıcı aday ve minimum çıktı hesaplar. MultiHopSwap sözleşmesini
dağıtmaz, işlem imzalamaz veya işlem göndermez. Pozitif teklif olsa bile
ready_for_execution alanı false kalır. Bir sonraki aşamada dağıtılan
sözleşmenin kanonik fabrika ve WETH ayarları doğrulanmalı, kullanıcının
giriş bakiyesi ve izni ile gerçek çağrı simüle edilmeli ve toplam gaz
ölçülmelidir. 500.000 gaz bir bütçe varsayımıdır. QuoterV2 gazı, doğrudan
MultiHopSwap çağrısının toplam gazı değildir. Başarısız işlem de gaz
harcayabilir. Raporun seçimi BtcTurk veya TRY dönüşümünü kapsamaz.
