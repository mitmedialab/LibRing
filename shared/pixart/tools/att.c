// Minimal LE ATT client: att ADDR [sec]  (sec: 1 low, 2 medium = encrypted with the bond)
// stdin lines: "w HANDLE HEX" write command, "r HANDLE HEX" write request, "R HANDLE" read request,
//              "M MTU" exchange MTU request
// (copied from recordings/2026-12-01_spo2_vs_sr16/tools/att.c, + R / M for SY01)
// stdout: "<unix time> rx <pdu hex>" for every received ATT PDU; "connected" / "closed"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <poll.h>
#include <sys/time.h>
#include <sys/socket.h>
#include <bluetooth/bluetooth.h>
#include <bluetooth/l2cap.h>
static double now(void){struct timeval t;gettimeofday(&t,0);return t.tv_sec+t.tv_usec/1e6;}
int main(int argc,char**argv){
  if(argc<2){fprintf(stderr,"usage\n");return 2;}
  int s=socket(AF_BLUETOOTH,SOCK_SEQPACKET,BTPROTO_L2CAP);
  struct sockaddr_l2 a={0}; a.l2_family=AF_BLUETOOTH; a.l2_cid=htobs(4); a.l2_bdaddr_type=BDADDR_LE_PUBLIC; bacpy(&a.l2_bdaddr,BDADDR_ANY);
  if(bind(s,(void*)&a,sizeof a)<0){perror("bind");return 1;}
  if(argc>2){struct bt_security sec={0};sec.level=atoi(argv[2]);if(setsockopt(s,SOL_BLUETOOTH,BT_SECURITY,&sec,sizeof sec)<0)perror("sec");}
  struct sockaddr_l2 d={0}; d.l2_family=AF_BLUETOOTH; d.l2_cid=htobs(4); d.l2_bdaddr_type=BDADDR_LE_PUBLIC; str2ba(argv[1],&d.l2_bdaddr);
  if(connect(s,(void*)&d,sizeof d)<0){perror("connect");return 1;}
  printf("%.3f connected\n",now());fflush(stdout);
  struct pollfd p[2]={{s,POLLIN,0},{0,POLLIN,0}};
  char line[1024];unsigned char buf[600];
  for(;;){
    if(poll(p,2,-1)<0)break;
    if(p[0].revents){int n=read(s,buf,sizeof buf);if(n<=0){printf("%.3f closed\n",now());fflush(stdout);break;}
      printf("%.3f rx ",now());for(int i=0;i<n;i++)printf("%02x",buf[i]);printf("\n");fflush(stdout);
      if(buf[0]==0x02){int m=getenv("ATT_MTU")?atoi(getenv("ATT_MTU")):23;unsigned char r[3]={0x03,m&255,m>>8};write(s,r,3);}           // MTU request
      else if(buf[0]==0x1d){unsigned char r[1]={0x1e};write(s,r,1);}           // indication -> confirm
      else if(buf[0]==0x06||buf[0]==0x08||buf[0]==0x10||buf[0]==0x04||buf[0]==0x0a){unsigned char r[5]={0x01,buf[0],buf[1],buf[2],0x0a};write(s,r,5);} // not found
    }
    if(p[1].revents){if(!fgets(line,sizeof line,stdin))break;
      char op;unsigned h;char hex[900]={0};if(sscanf(line,"%c %x %899s",&op,&h,hex)<2)continue;
      unsigned char o[600];int n=0;
      if(op=='X'){for(int i=0;hex[i]&&hex[i+1];i+=2){unsigned v;sscanf(hex+i,"%2x",&v);o[n++]=v;}if(write(s,o,n)<0){perror("write");break;}continue;} // raw PDU: "X 0 <hex>"
      if(op=='M'){o[n++]=0x02;o[n++]=h&255;o[n++]=h>>8;if(write(s,o,n)<0){perror("write");break;}continue;}
      o[n++]=op=='R'?0x0a:op=='r'?0x12:0x52;o[n++]=h&255;o[n++]=h>>8;
      for(int i=0;hex[i]&&hex[i+1];i+=2){unsigned v;sscanf(hex+i,"%2x",&v);o[n++]=v;}
      if(write(s,o,n)<0){perror("write");break;}
    }
  }
  close(s);return 0;
}
