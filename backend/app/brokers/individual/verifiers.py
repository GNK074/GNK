"""Individual account validation only. No order APIs are invoked."""
from dataclasses import dataclass,field
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
import re
import httpx

@dataclass
class VerifiedSession:
    account_identifier:str
    credentials:dict=field(repr=False)
    expires_at:datetime | None=None
    expiry_basis:str='local_session_deadline'
    profile:dict=field(default_factory=dict)


def profile_capabilities(segments, details=None):
    details = details or {}
    def safe_labels(values):
        if not isinstance(values, list):
            return []
        return [item.strip() for item in values[:30] if isinstance(item, str) and 0 < len(item.strip()) <= 32
                and all(character.isascii() and (character.isalnum() or character in ' /_-') for character in item)]
    return {
        'segments': safe_labels(segments),
        'products': safe_labels(details.get('products')),
        'order_types': safe_labels(details.get('order_types')),
    }

class ValidationError(ValueError):pass


class ProfileRequestError(ValidationError):
    def __init__(self, response=None):
        self.response = response
        super().__init__('Broker profile request failed')


class UpstoxProfileError(ValidationError):
    def __init__(self, message, status=422):
        self.status = status
        super().__init__(message)

def session_deadline(hour,minute=0):
    current=datetime.now(ZoneInfo('Asia/Kolkata'))
    deadline=current.replace(hour=hour,minute=minute,second=0,microsecond=0)
    if deadline<=current:deadline+=timedelta(days=1)
    return deadline.astimezone(timezone.utc)

def identity(value):
    if not isinstance(value,(str,int)) or isinstance(value,bool) or not str(value).strip():raise ValidationError('Broker did not return an account identity')
    return str(value).strip()

class ProfileVerifier:
    def __init__(self,transport=None):self.transport=transport
    def request(self,method,url,**kwargs):
        try:
            with httpx.Client(transport=self.transport,timeout=15,follow_redirects=False) as client:
                response=client.request(method,url,**kwargs)
                response.raise_for_status()
                data=response.json()
                if not isinstance(data,dict):raise ValueError()
                return data
        except httpx.HTTPStatusError as error:
            raise ProfileRequestError(error.response) from None
        except httpx.RequestError:
            raise ProfileRequestError() from None
        except Exception:
            raise ValidationError('Broker authentication failed. Check your individual API credentials and token validity.') from None

class DhanVerifier(ProfileVerifier):
    def validate(self,c):
        from app.brokers.dhan.client import DhanClient,DhanError
        try:d=DhanClient(str(c['client_id']),c['access_token'],self.transport).profile()
        except DhanError:raise ValidationError('Dhan authentication failed. Check the client ID, access token and token validity.') from None
        account=identity(d.get('dhanClientId'))
        try:
            raw=d['tokenValidity']
            try:expiry=datetime.strptime(raw,'%d/%m/%Y %H:%M').replace(tzinfo=ZoneInfo('Asia/Kolkata'))
            except ValueError:expiry=datetime.fromisoformat(raw)
            if expiry.tzinfo is None:expiry=expiry.replace(tzinfo=ZoneInfo('Asia/Kolkata'))
            expiry=expiry.astimezone(timezone.utc)
            if expiry<=datetime.now(timezone.utc):raise ValueError()
        except Exception:raise ValidationError('Dhan did not return a usable future token expiry') from None
        segment = d.get('activeSegment')
        return VerifiedSession(account,{'access_token':c['access_token']},expiry,'broker_reported',
                               profile_capabilities(segment.split(',') if isinstance(segment, str) else []))

class ZerodhaVerifier(ProfileVerifier):
    def validate(self,c):
        response=self.request('GET','https://api.kite.trade/user/profile',headers={'X-Kite-Version':'3','Authorization':'token '+c['api_key']+':'+c['access_token']})
        if response.get('status')!='success':raise ValidationError('Zerodha rejected this API session')
        account=identity(response.get('data',{}).get('user_id'))
        return VerifiedSession(account,{'api_key':c['api_key'],'access_token':c['access_token']},session_deadline(6),'documented_daily_boundary',
                               profile_capabilities(response['data'].get('exchanges'), response['data']))

class UpstoxVerifier(ProfileVerifier):
    def validate(self,c):
        try:
            response = self.request('GET', 'https://api.upstox.com/v2/user/profile',
                                    headers={'Authorization': 'Bearer ' + c['access_token'],
                                             'Accept': 'application/json'})
        except ProfileRequestError as error:
            upstream = error.response
            if upstream is None or upstream.status_code >= 500:
                raise UpstoxProfileError('Upstox could not be reached. Try again shortly.', 503) from None
            if upstream.status_code == 429:
                raise UpstoxProfileError('Upstox is limiting verification requests. Try again shortly.', 429) from None
            try:
                inactive_segments = any(item.get('errorCode') == 'UDAPI100058'
                                        for item in upstream.json().get('errors', []))
            except (ValueError, TypeError, AttributeError):
                inactive_segments = False
            if inactive_segments:
                raise UpstoxProfileError('Upstox reports no active trading segments. Reactivate a segment in Upstox, then reconnect.') from None
            if upstream.status_code == 401:
                raise UpstoxProfileError('Upstox rejected the access token. Generate a fresh Upstox API access token.') from None
            if upstream.status_code == 403:
                raise UpstoxProfileError('Upstox denied profile access. Use an access token with Upstox Profile API access.') from None
            raise UpstoxProfileError('Upstox could not verify this access token.') from None
        profile = response.get('data')
        if response.get('status') != 'success' or not isinstance(profile, dict):
            raise UpstoxProfileError('Upstox did not return a usable profile.')
        if profile.get('is_active') is not True:
            raise UpstoxProfileError('Upstox did not confirm that this account is active. Check your account status in Upstox.')
        return VerifiedSession(identity(profile.get('user_id')), {'access_token': c['access_token']},
                               session_deadline(3, 30), 'documented_daily_boundary',
                               profile_capabilities(profile.get('exchanges'), profile))

class FyersVerifier(ProfileVerifier):
    def validate(self,c):
        response=self.request('GET','https://api-t1.fyers.in/api/v3/profile',headers={'Authorization':c['app_id']+':'+c['access_token']})
        if response.get('s')!='ok' or response.get('code')!=200:raise ValidationError('FYERS rejected this API session')
        return VerifiedSession(identity(response.get('data',{}).get('fy_id')),{'app_id':c['app_id'],'access_token':c['access_token']},session_deadline(6,30),'documented_daily_boundary')

class AngelOneVerifier(ProfileVerifier):
    def validate(self,c):
        from app.core.config import settings
        import ipaddress,socket,uuid
        if not settings.broker_egress_ip:raise ValidationError('The server operator must configure BROKER_EGRESS_IP before Angel One validation')
        try:public_ip=str(ipaddress.ip_address(settings.broker_egress_ip))
        except ValueError:raise ValidationError('Server broker egress IP configuration is invalid') from None
        local_ip=socket.gethostbyname(socket.gethostname())
        mac=':'.join(f'{uuid.getnode():012x}'[i:i+2] for i in range(0,12,2))
        headers={'Authorization':'Bearer '+c['jwt_token'],'X-PrivateKey':c['api_key'],'X-UserType':'USER','X-SourceID':'WEB','X-ClientLocalIP':local_ip,'X-ClientPublicIP':public_ip,'X-MACAddress':mac,'Content-Type':'application/json','Accept':'application/json'}
        response=self.request('GET','https://apiconnect.angelone.in/rest/secure/angelbroking/user/v1/getProfile',headers=headers)
        if response.get('status') is not True:raise ValidationError('Angel One rejected this API session')
        return VerifiedSession(identity(response.get('data',{}).get('clientcode')),{'api_key':c['api_key'],'jwt_token':c['jwt_token']},session_deadline(0),'documented_daily_boundary')

class FivePaisaVerifier(ProfileVerifier):
    def validate(self,c):
        response=self.request('POST','https://Openapi.5paisa.com/VendorsAPI/Service1.svc/GetAccessToken',json={'head':{'Key':c['app_key']},'body':{'RequestToken':c['request_token'],'EncryKey':c['encryption_key'],'UserId':c['user_id']}})
        body=response.get('body',{});status=body.get('Status')
        if type(status) is not int or status!=0 or response.get('head',{}).get('Status')!=0 or not isinstance(body.get('AccessToken'),str) or not body['AccessToken']:raise ValidationError('5paisa request-token exchange was rejected')
        return VerifiedSession(identity(body.get('ClientCode')),{'app_key':c['app_key'],'access_token':body['AccessToken']},session_deadline(23,59),'documented_daily_boundary')

class IciciVerifier(ProfileVerifier):
    def validate(self,c):
        response=self.request('GET','https://api.icicidirect.com/breezeapi/api/v1/customerdetails',json={'SessionToken':c['api_session'],'AppKey':c['app_key']})
        data=response.get('Success',{})
        if response.get('Status')!=200 or response.get('Error') or not isinstance(data,dict) or not data.get('session_token'):raise ValidationError('ICICI Breeze rejected this API session')
        # Provider lifetime is not assumed. A short local deadline requires revalidation.
        return VerifiedSession(identity(data.get('idirect_userid')),{'app_key':c['app_key'],'session_token':data['session_token']},datetime.now(timezone.utc)+timedelta(hours=1),'local_one_hour_deadline')

class GrowwVerifier(ProfileVerifier):
    def validate(self, credentials):
        token = credentials['access_token']
        response = self.request('GET', 'https://api.groww.in/v1/user/detail', headers={
            'Authorization': 'Bearer ' + token, 'Accept': 'application/json', 'X-API-VERSION': '1.0',
        })
        profile = response.get('payload')
        if response.get('status') != 'SUCCESS' or not isinstance(profile, dict):
            raise ValidationError('Groww rejected this API session')
        return VerifiedSession(identity(profile.get('ucc')), {'access_token': token}, session_deadline(6),
                               'documented_daily_boundary', profile_capabilities(profile.get('active_segments')))


class AliceBlueVerifier(ProfileVerifier):
    def validate(self, credentials):
        token = credentials['access_token']
        response = self.request('GET', 'https://a3.aliceblueonline.com/open-api/od/v1/profile', headers={
            'Authorization': 'Bearer ' + token, 'Accept': 'application/json',
        })
        profiles = response.get('result')
        if response.get('status') != 'Ok' or not isinstance(profiles, list) or len(profiles) != 1:
            raise ValidationError('Alice Blue rejected this API session')
        profile = profiles[0]
        if not isinstance(profile, dict) or profile.get('accountStatus') != 'Activated':
            raise ValidationError('Alice Blue did not confirm an active account')
        # The provider profile authenticates the token. Its exp only bounds GNK's session lifetime.
        import jwt
        try:
            expiry = jwt.decode(token, options={'verify_signature': False})['exp']
            deadline = min(datetime.fromtimestamp(expiry, timezone.utc), datetime.now(timezone.utc) + timedelta(hours=1))
        except (jwt.InvalidTokenError, KeyError, OSError, OverflowError, TypeError, ValueError):
            raise ValidationError('Alice Blue did not supply a usable session expiry') from None
        return VerifiedSession(identity(profile.get('clientId')), {'access_token': token}, deadline,
                               'broker_expiry_capped', profile_capabilities(profile.get('exchanges'), {
                                   'products': profile.get('products'), 'order_types': profile.get('orderComplexity'),
                               }))


class ShoonyaVerifier(ProfileVerifier):
    def validate(self, credentials):
        token = credentials['access_token']
        response = self.request('POST', 'https://api.shoonya.com/NorenWClientAPI/UserDetails', headers={
            'Authorization': 'Bearer ' + token, 'Content-Type': 'text/plain',
        }, content='jData={}')
        if response.get('stat') != 'Ok':
            raise ValidationError('Shoonya rejected this API session')
        products = response.get('prarr')
        product_codes = [item.get('prd') for item in products if isinstance(item, dict)] if isinstance(products, list) else []
        profile = profile_capabilities(response.get('exarr'), {
            'products': product_codes, 'order_types': response.get('orarr'),
        })
        return VerifiedSession(identity(response.get('actid')), {'access_token': token},
                               datetime.now(timezone.utc) + timedelta(hours=1), 'local_one_hour_deadline', profile)


class KotakNeoVerifier(ProfileVerifier):
    def validate(self, credentials):
        client_id = credentials['client_id']
        phone = credentials['mobile_number']
        totp = credentials['totp_code']
        if not re.fullmatch(r'[A-Za-z0-9]{2,32}', client_id) or not re.fullmatch(r'\+[1-9][0-9]{7,14}', phone) or not re.fullmatch(r'[0-9]{6}', totp):
            raise ValidationError('Enter the Kotak UCC, phone with country code and current six-digit TOTP')
        response = self.request('POST', 'https://mis.kotaksecurities.com/login/1.0/tradeApiLogin', headers={
            'Authorization': credentials['access_token'], 'neo-fin-key': 'neotradeapi',
        }, json={'ucc': client_id, 'mobileNumber': phone, 'totp': totp})
        session = response.get('data')
        if not isinstance(session, dict) or session.get('status') != 'success' or session.get('kType') != 'View':
            raise ValidationError('Kotak Neo rejected this API session')
        token = session.get('token')
        session_id = session.get('sid')
        if not isinstance(token, str) or not token or not isinstance(session_id, str) or not session_id:
            raise ValidationError('Kotak Neo did not return a view session')
        reported = session.get('ucc')
        if isinstance(reported, str):
            mask = ''.join('[A-Za-z0-9]' if char == '*' else re.escape(char) for char in reported)
            if not re.fullmatch(mask, client_id, re.IGNORECASE):
                raise ValidationError('Kotak Neo returned a different account')
        # The provider authenticates the submitted UCC using the registered mobile
        # and TOTP. The second step would require MPIN and grant a trade session.
        return VerifiedSession(client_id, {'view_token': token, 'view_session_id': session_id},
                               datetime.now(timezone.utc) + timedelta(minutes=15), 'local_view_deadline')


VERIFIERS={'dhan':DhanVerifier,'zerodha':ZerodhaVerifier,'upstox':UpstoxVerifier,'fyers':FyersVerifier,'angelone':AngelOneVerifier,'5paisa':FivePaisaVerifier,'icici':IciciVerifier,'groww':GrowwVerifier,'aliceblue':AliceBlueVerifier,'shoonya':ShoonyaVerifier,'kotakneo':KotakNeoVerifier}
